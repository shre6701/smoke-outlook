"""GRAP orders and schedules from CAQM (caqm.nic.in), Stage 4.

The CAQM website lists documents through the same public JSON feed its pages use:
  - Home/GetLatestDocumentPolicy / GetArchiveDocumentPolicy (category 10 = GRAP;
    subcategory 18 = GRAP Orders, 17 = GRAP Schedules)
  - Home/GetSearchData (site search; finds older orders no longer in the lists)
  - DMSAPI Document/GetAllDocuments?documentId=N -> file path under FileUploadDomain/
Only documents CAQM files as "GRAP Orders" or "GRAP Schedules" are kept, issued on or after
1 Oct 2022 (orders) or any date (schedules). Polite: one request at a time, a pause between.

    uv run python -m ingest.grap fetch     # list, resolve, download new PDFs, store
    uv run python -m ingest.grap text      # PDF text per page (OCR is a later step)
"""

import hashlib
import json
import re
import sys
import time
from datetime import date
from pathlib import Path

from ingest import config, db
from ingest.http import get

SITE = "https://caqm.nic.in/"
API = SITE + "website/api/Home/"
DMS = SITE + "DMSAPI/api/Document/GetAllDocuments"
FILES = SITE + "FileUploadDomain/"
DIR = config.DATA_DIR / "grap"
PDF_DIR = DIR / "pdf"
CATEGORY = 10
SUBCATS = {18: "order", 17: "schedule"}
KINDS = {"GRAP Orders": "order", "GRAP Schedules": "schedule", "GRAP Schedule": "schedule"}
MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august",
          "september", "october", "november", "december")  # fmt: skip
SEARCH_TERMS = ("GRAP", "Stage-I", "Stage-II", "Stage-III", "Stage-IV", "Revocation",
                "Implementation of actions")  # fmt: skip
SINCE = date(2022, 10, 1)
PAUSE_S = 1.5

SCHEMA = """
CREATE TABLE IF NOT EXISTS grap_document (
    doc_id      integer PRIMARY KEY,          -- CAQM DMS document id
    kind        text NOT NULL CHECK (kind IN ('order', 'schedule')),
    title       text NOT NULL,
    issue_date  date,
    url         text NOT NULL,                -- source PDF on caqm.nic.in
    sha256      text NOT NULL,
    n_pages     integer,
    text_chars  integer,                      -- characters of embedded text (0 = scanned)
    fetched_at  timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS grap_page (
    doc_id  integer REFERENCES grap_document(doc_id) ON DELETE CASCADE,
    page    integer NOT NULL,                 -- 1-based, as printed in citations
    text    text NOT NULL,
    method  text NOT NULL,                    -- 'pdf' (embedded) or 'ocr'
    PRIMARY KEY (doc_id, page)
);
"""


def _json(url: str) -> list[dict]:
    time.sleep(PAUSE_S)
    return get(url, timeout=60).json().get("data") or []


def candidate_ids() -> dict[int, str]:
    """Document id -> title from the GRAP lists and the site search."""
    out: dict[int, str] = {}
    for sub in SUBCATS:
        for which in ("Latest", "Archive"):
            for x in _json(f"{API}Get{which}DocumentPolicy?category={CATEGORY}&subcategory={sub}"):
                if x.get("documentId"):
                    out[int(x["documentId"])] = x.get("title") or ""
    for term in SEARCH_TERMS:
        for x in _json(f"{API}GetSearchData?searchdata={term}"):
            if x.get("documentId"):
                out.setdefault(int(x["documentId"]), x.get("title") or "")
    return out


def resolve(doc_id: int) -> dict | None:
    """DMS record for one id, or None if it is not a GRAP order or schedule."""
    time.sleep(PAUSE_S)
    rec = (get(DMS, params={"documentId": doc_id}, timeout=60).json().get("data") or [None])[0]
    if not rec or rec.get("documentSubCategoryEnglish") not in KINDS or not rec.get("documentPath"):
        return None
    return rec


def title_date(title: str) -> date | None:
    """'Order dated 09.03.2023 ...' / 'dt. 13.12.2024' -> date (CAQM re-uploads old orders,
    so the upload date is not the order date)."""
    m = re.search(r"(?:dated|dt\.?)\s*(\d{1,2})[./-](\d{1,2})[./-]\s*(\d{4})", title or "", re.I)
    if m:
        try:
            return date(int(m[3]), int(m[2]), int(m[1]))
        except ValueError:
            return None
    m = re.search(rf"({'|'.join(MONTHS)}),?\s+(\d{{4}})", (title or "").lower())
    return date(int(m[2]), MONTHS.index(m[1]) + 1, 1) if m else None


def _issue_date(rec: dict, title: str) -> date | None:
    if d := title_date(title) or title_date(rec.get("documentName") or ""):
        return d
    for k in ("documentIssueDate", "documentUploadDate"):
        v = rec.get(k)
        if v:
            return date.fromisoformat(v[:10])
    return None


def fetch(conn) -> str:
    conn.execute(SCHEMA)
    have = {r[0] for r in conn.execute("SELECT doc_id FROM grap_document")}
    PDF_DIR.mkdir(parents=True, exist_ok=True)
    titles = candidate_ids()
    new = skipped = 0
    for doc_id, title in sorted(titles.items()):
        if doc_id in have:
            continue
        rec = resolve(doc_id)
        if rec is None:
            skipped += 1
            continue
        kind, issued = KINDS[rec["documentSubCategoryEnglish"]], _issue_date(rec, title)
        if kind == "order" and issued is not None and issued < SINCE:
            skipped += 1
            continue
        url = FILES + rec["documentPath"]
        time.sleep(PAUSE_S)
        body = get(url, timeout=120).content
        if not body.startswith(b"%PDF"):
            skipped += 1
            continue
        (PDF_DIR / f"{doc_id}.pdf").write_bytes(body)
        conn.execute(
            "INSERT INTO grap_document (doc_id, kind, title, issue_date, url, sha256)"
            " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (doc_id) DO NOTHING",
            (doc_id, kind, title or rec.get("documentName") or "", issued, url,
             hashlib.sha256(body).hexdigest()),
        )  # fmt: skip
        conn.commit()
        new += 1
    for doc_id, title in conn.execute("SELECT doc_id, title FROM grap_document").fetchall():
        if d := title_date(title):  # rows stored before dates came from titles
            conn.execute("UPDATE grap_document SET issue_date = %s WHERE doc_id = %s", (d, doc_id))
    conn.execute("DELETE FROM grap_document WHERE kind = 'order' AND issue_date < %s", (SINCE,))
    conn.commit()
    (DIR / "candidates.json").write_text(json.dumps(titles, ensure_ascii=False, indent=0))
    total = conn.execute("SELECT kind, count(*) FROM grap_document GROUP BY kind").fetchall()
    return (f"{len(titles)} candidates, {new} new, {skipped} not GRAP or too old;"
            f" stored {dict(total)}")  # fmt: skip


def text(conn) -> str:
    """Embedded text per page; pages with almost none are left for OCR."""
    from pypdf import PdfReader

    conn.execute(SCHEMA)
    rows = conn.execute("SELECT doc_id FROM grap_document WHERE n_pages IS NULL").fetchall()
    for (doc_id,) in rows:
        pages = [p.extract_text() or "" for p in PdfReader(PDF_DIR / f"{doc_id}.pdf").pages]
        for i, t in enumerate(pages, 1):
            conn.execute(
                "INSERT INTO grap_page VALUES (%s, %s, %s, 'pdf') ON CONFLICT DO NOTHING",
                (doc_id, i, t.replace("\x00", "")),
            )
        conn.execute("UPDATE grap_document SET n_pages = %s, text_chars = %s WHERE doc_id = %s",
                     (len(pages), sum(len(t.strip()) for t in pages), doc_id))  # fmt: skip
        conn.commit()
    scanned = conn.execute(
        "SELECT count(*) FROM grap_document WHERE text_chars < 200 * n_pages").fetchone()[0]
    return f"{len(rows)} documents read; {scanned} look scanned (need OCR)"


OCR_PYTHON = Path.home() / ".cache" / "smoke-outlook-ocr" / "bin" / "python"
MIN_PAGE_CHARS = 200


def ocr(conn) -> str:
    """OCR the pages with (almost) no embedded text, in a separate Python 3.13 env
    (see ingest/grap_ocr.py for how to build it)."""
    import os
    import subprocess
    import tempfile

    py = Path(os.environ.get("GRAP_OCR_PYTHON", OCR_PYTHON))
    if not py.exists():
        raise SystemExit(f"OCR env missing: {py} (see ingest/grap_ocr.py)")
    todo: dict[int, list[int]] = {}
    for doc_id, page in conn.execute(
            "SELECT doc_id, page FROM grap_page WHERE method = 'pdf'"
            " AND length(trim(text)) < %s ORDER BY 1, 2", (MIN_PAGE_CHARS,)).fetchall():
        todo.setdefault(doc_id, []).append(page)
    for doc_id, pages in todo.items():
        with tempfile.NamedTemporaryFile(suffix=".json") as tmp:
            subprocess.run([str(py), str(Path(__file__).with_name("grap_ocr.py")),
                            str(PDF_DIR / f"{doc_id}.pdf"), tmp.name, *map(str, pages)],
                           check=True)  # fmt: skip
            got = json.loads(Path(tmp.name).read_text())
        for page, t in got.items():
            conn.execute("UPDATE grap_page SET text = %s, method = 'ocr'"
                         " WHERE doc_id = %s AND page = %s", (t, doc_id, int(page)))  # fmt: skip
        conn.execute("UPDATE grap_document SET text_chars = (SELECT sum(length(trim(text)))"
                     " FROM grap_page WHERE doc_id = %s) WHERE doc_id = %s", (doc_id, doc_id))
        conn.commit()
    return f"OCR: {sum(map(len, todo.values()))} pages in {len(todo)} documents"


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "fetch"
    with db.connect() as c:
        print({"fetch": fetch, "text": text, "ocr": ocr}[cmd](c))
    sys.exit(0)
