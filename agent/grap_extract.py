"""Stage 4: extract GRAP orders and per-stage restrictions from CAQM PDFs (scratch agent).

Plain OpenAI-compatible client (agent/llm.py). The model must quote the page it read each
field from; a field is trusted only if its quote is found on that page (whitespace and case
ignored). Anything else, or a missing field, goes to the review CSV, never silently in.

    uv run python -m agent.grap_extract orders
    uv run python -m agent.grap_extract schedules
"""

import csv
import re
import sys
from datetime import date

from agent import llm
from ingest import config, db

REVIEW = config.DATA_DIR / "grap" / "review.csv"
USER_TYPES = ("citizens", "vehicles and transport", "construction and demolition",
              "industry and power", "roads and dust", "schools and offices",
              "government agencies")  # fmt: skip
CHUNK_PAGES = 2  # 4-page chunks stopped early and skipped Stage IV in one schedule
# The hand-check found AQI values that were stage bounds ("AQI >450", "301-400") read as
# measurements; any AQI equal to a bound goes to review.
AQI_BOUNDS = {200, 201, 300, 301, 400, 401, 450}
MAX_PAGE_CHARS = 6000

SCHEMA = """
CREATE TABLE IF NOT EXISTS grap_order (
    doc_id        integer REFERENCES grap_document(doc_id) ON DELETE CASCADE,
    n             integer NOT NULL,             -- action number within the order
    order_date    date,
    effective     timestamp,                    -- local time (IST) the action takes effect
    stage         integer CHECK (stage BETWEEN 1 AND 4),
    action        text CHECK (action IN ('invoke', 'revoke')),
    aqi           integer,                      -- AQI cited as the reason, if any
    basis         text,                         -- observed / forecast / pre-emptive / court / other
    reason        text,
    page          integer,                      -- source page of the stage / action quote
    quote         text,
    verified      boolean NOT NULL,             -- every quote found on its page
    PRIMARY KEY (doc_id, n)
);
CREATE TABLE IF NOT EXISTS grap_restriction (
    doc_id     integer REFERENCES grap_document(doc_id) ON DELETE CASCADE,
    stage      integer NOT NULL CHECK (stage BETWEEN 1 AND 4),
    item       text NOT NULL,                   -- item number as printed, e.g. '7' or '3(a)'
    user_type  text NOT NULL,
    agency     text,
    text       text NOT NULL,                   -- short plain summary of the action
    page       integer NOT NULL,
    quote      text NOT NULL,
    verified   boolean NOT NULL,
    PRIMARY KEY (doc_id, stage, item)
);
"""

ORDER_PROMPT = """You read one official CAQM order about GRAP (Graded Response Action Plan) in
Delhi-NCR. Pages are marked [page N]. Return JSON only:
{"order_date": "YYYY-MM-DD", "actions": [{"stage": 1-4, "action": "invoke" or "revoke",
  "effective": "YYYY-MM-DD HH:MM" (24 h IST, null if not stated), "page": N,
  "quote": "exact words from that page naming the stage and the action"}],
 "aqi": integer AQI the order cites as the trigger or null, "aqi_page": N or null,
 "aqi_quote": "exact words with the AQI value" or null,
 "basis": "observed" | "forecast" | "pre-emptive" | "court" | "other",
 "reason": "one short sentence, from the order"}
Rules:
- One entry per stage THIS order invokes or revokes. Stages that "remain invoked" or
  "continue" are not actions (revoking Stage III while I and II remain = one entry).
- Orders that change no stage (clarifications, exemptions, school or construction orders,
  committee changes, corrigenda) have "actions": [].
- "effective": only a clock time the order states for the action; "with immediate effect"
  and no time stated -> null. Never invent a time.
- "aqi": an AQI value the order reports as measured or forecast, not a stage threshold
  (e.g. not 450 from "AQI >450").
- Quotes copied exactly from the page, 5 to 25 words, no "...". Use null when the order does
  not say. Do not guess."""

SCHEDULE_PROMPT = """You read pages of the official CAQM GRAP schedule (list of actions per
stage for Delhi-NCR). Pages are marked [page N]. Return JSON only:
{"items": [{"stage": 1-4, "item": "number as printed", "user_type": one of {types},
  "agency": "agencies responsible, short" or null, "text": "the action in plain words,
  at most 20 words", "page": N, "quote": "exact words from that page, 5 to 25 words"}]}
Rules: one entry per numbered action on these pages; the stage is the stage heading the
item sits under (it may start on an earlier page: the current stage at the first page is {stage}).
Copy quotes exactly. Skip preambles, notes, signatures and "copy to" / distribution
lists of officers or offices: they are not actions.""".replace(
    "{types}", str(list(USER_TYPES)))


MATCH = 90  # % similarity of the quote to its best-matching stretch of the page


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def found(quote: str | None, page_text: str) -> bool:
    """Quote is on the page, allowing OCR noise in the PDF's text layer ('2Ol' for '201')."""
    from rapidfuzz import fuzz

    q = _norm(quote)
    return len(q) >= 10 and fuzz.partial_ratio(q, _norm(page_text)) >= MATCH


def locate(quote: str | None, pages: dict[int, str], cited) -> int | None:
    """Page the quote is on: the cited page if it matches, else the only other page that
    does (models sometimes cite the wrong page). None if not found."""
    cited = _int(cited)
    if cited in pages and found(quote, pages[cited]):
        return cited
    hits = [k for k, t in pages.items() if found(quote, t)]
    return hits[0] if len(hits) == 1 else None


def _pages(conn, doc_id: int) -> dict[int, str]:
    return dict(conn.execute("SELECT page, text FROM grap_page WHERE doc_id = %s ORDER BY page",
                             (doc_id,)).fetchall())  # fmt: skip


def _render(pages: dict[int, str], keys) -> str:
    return "\n\n".join(f"[page {k}]\n{pages[k][:MAX_PAGE_CHARS]}" for k in keys)


def _date(s) -> date | None:
    try:
        return date.fromisoformat(str(s)[:10])
    except ValueError:
        return None


def _ts(s) -> str | None:
    m = re.fullmatch(r"(\d{4}-\d{2}-\d{2})[ T](\d{1,2}):(\d{2})", str(s or "").strip())
    return f"{m[1]} {int(m[2]):02d}:{m[3]}" if m and int(m[2]) < 24 else None


def _int(x) -> int | None:
    try:
        return int(x)
    except (TypeError, ValueError):
        return None


def _review(rows: list[dict]) -> None:
    if not rows:
        return
    fields = ["doc_id", "table", "field", "value", "page", "why", "url"]
    old = list(csv.DictReader(REVIEW.open(newline=""))) if REVIEW.exists() else []
    keep, seen = [], set()
    for r in old + [{k: str(r.get(k, "")) for k in fields} for r in rows]:
        key = (r["doc_id"], r["table"], r["field"])  # re-runs replace, never duplicate
        if key not in seen:
            seen.add(key)
            keep.append(r)
    with REVIEW.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(keep)


def orders(conn) -> str:
    conn.execute(SCHEMA)
    docs = conn.execute(
        "SELECT d.doc_id, d.title, d.url FROM grap_document d WHERE d.kind = 'order'"
        " AND d.text_chars > 0 AND NOT EXISTS (SELECT 1 FROM grap_order o"
        " WHERE o.doc_id = d.doc_id) ORDER BY d.issue_date").fetchall()
    n_ok = n_rev = 0
    for doc_id, title, url in docs:
        pages = _pages(conn, doc_id)
        msg = [{"role": "system", "content": ORDER_PROMPT},
               {"role": "user", "content": f"Title: {title}\n\n{_render(pages, pages)}"}]
        out = llm.parse_json(llm.chat(msg))
        review = []
        aqi_ok = out.get("aqi") is None or locate(out.get("aqi_quote"), pages,
                                                  out.get("aqi_page")) is not None
        if aqi_ok and _int(out.get("aqi")) in AQI_BOUNDS:
            review.append({"field": "aqi", "value": out.get("aqi"), "page": out.get("aqi_page"),
                           "why": "AQI equals a stage bound; may be a threshold, not a reading"})
        if not aqi_ok:
            review.append({"field": "aqi", "value": out.get("aqi"), "page": out.get("aqi_page"),
                           "why": "AQI quote not found on page"})
        acts = out.get("actions") or []
        if not acts:
            review.append({"field": "actions", "value": "", "page": "", "why": "no action found"})
        for n, a in enumerate(acts, 1):
            page = locate(a.get("quote"), pages, a.get("page"))
            ok = page is not None and aqi_ok
            if page is None:
                review.append({"field": f"action {n}", "value": f"stage {a.get('stage')} "
                               f"{a.get('action')}", "page": a.get("page"),
                               "why": "quote not found on page"})  # fmt: skip
            stage = a.get("stage") if a.get("stage") in (1, 2, 3, 4) else None
            action = a.get("action") if a.get("action") in ("invoke", "revoke") else None
            conn.execute(
                "INSERT INTO grap_order VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (doc_id, n, _date(out.get("order_date")), _ts(a.get("effective")), stage,
                 action, _int(out.get("aqi")) if aqi_ok else None, out.get("basis"),
                 out.get("reason"), page or _int(a.get("page")), a.get("quote"),
                 ok and stage is not None and action is not None),
            )  # fmt: skip
        for r in review:
            r.update(doc_id=doc_id, table="grap_order", url=url)
        _review(review)
        conn.commit()
        n_rev += bool(review)
        n_ok += not review
    return f"{len(docs)} orders read: {n_ok} fully verified, {n_rev} with fields to review"


ROMAN = {"I": 1, "II": 2, "III": 3, "IV": 4}
HEADING = re.compile(r"Stage\s*[-–]?\s*(IV|III|II|I)\s*[-–:]\s*[‘'\"(]", re.I)
PIN = re.compile(r"\b[1-8][0-9OlI]{2}\s?[0-9OlI]{3}\b")  # postal PIN codes (OCR-tolerant)
COPY_TO = re.compile(r"(?im)^\s*copy (also )?to\b")


def stage_at_end(text: str, default):
    """Last stage heading on a page ('Stage IV – ‘Severe +’ ...'), else the default."""
    hits = HEADING.findall(text or "")
    return ROMAN[hits[-1].upper()] if hits else default


def is_distribution(text: str) -> bool:
    """A page of addressees (postal addresses, 'Copy also to:'), not schedule actions.
    Schedules have no PIN codes; the Nov 2024 amendment has 7-16 per address page."""
    return len(PIN.findall(text or "")) >= 5 or bool(COPY_TO.search(text or ""))


def _schedule_items(pages: dict[int, str], chunk: list[int], stage) -> list[dict]:
    """Items on these pages; a reply cut off at the token limit is retried page by page."""
    msg = [{"role": "system", "content": SCHEDULE_PROMPT.replace("{stage}", str(stage))},
           {"role": "user", "content": _render(pages, chunk)}]
    try:
        return llm.parse_json(llm.chat(msg, max_tokens=8000)).get("items") or []
    except ValueError:
        if len(chunk) == 1:
            raise
    out = []
    for k in chunk:
        items = _schedule_items(pages, [k], stage)
        stage = next((it["stage"] for it in reversed(items) if it.get("stage") in (1, 2, 3, 4)),
                     stage)  # fmt: skip
        out += items
    return out


def schedules(conn) -> str:
    conn.execute(SCHEMA)
    docs = conn.execute(
        "SELECT d.doc_id, d.url FROM grap_document d WHERE d.kind = 'schedule'"
        " AND d.text_chars > 0 AND NOT EXISTS (SELECT 1 FROM grap_restriction r"
        " WHERE r.doc_id = d.doc_id) ORDER BY d.issue_date").fetchall()
    total = rev = 0
    for doc_id, url in docs:
        pages = _pages(conn, doc_id)
        keys = [k for k in sorted(pages) if not is_distribution(pages[k])]
        stage, review, seen = "unknown", [], set()
        for i in range(0, len(keys), CHUNK_PAGES):
            chunk = keys[i:i + CHUNK_PAGES]
            items = _schedule_items(pages, chunk, stage)
            for k in chunk:  # stage for the next chunk from the printed headings
                stage = stage_at_end(pages[k], stage)
            for it in items:
                st, item = it.get("stage"), str(it.get("item") or "").strip()
                if st not in (1, 2, 3, 4) or not item or (st, item) in seen:
                    continue
                seen.add((st, item))
                page = locate(it.get("quote"), pages, it.get("page"))
                ok = page is not None
                utype = it.get("user_type") if it.get("user_type") in USER_TYPES else None
                if not ok or utype is None:
                    review.append({"doc_id": doc_id, "table": "grap_restriction",
                                   "field": f"stage {st} item {item}", "value": it.get("text"),
                                   "page": it.get("page"), "url": url,
                                   "why": "quote not found on page" if not ok
                                   else "user type not in list"})  # fmt: skip
                conn.execute(
                    "INSERT INTO grap_restriction VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)"
                    " ON CONFLICT DO NOTHING",
                    (doc_id, st, item, utype or "unclassified", it.get("agency"),
                     it.get("text") or "", page or _int(it.get("page")) or chunk[0],
                     it.get("quote") or "",
                     ok and utype is not None),
                )  # fmt: skip
                total += 1
        _review(review)
        rev += len(review)
        conn.commit()
    return f"{len(docs)} schedules read: {total} actions, {rev} to review"


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "orders"
    with db.connect() as c:
        print({"orders": orders, "schedules": schedules}[cmd](c))
    sys.exit(0)
