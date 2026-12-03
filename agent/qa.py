"""Stage 6: in-app questions, answered by search only — no language model (user questions are
user data and never go to the trial LLM endpoint; DECISIONS 2026-12-03).

Every answer is a list of cited items: GRAP schedule rules (machine-read, quote found on the
PDF page), CAQM order pages (full-text search), the stage in force now, or measured air in a
city. Each carries its source PDF and page. Unofficial. Questions are not logged or stored.

    uv run python -m agent.qa "is construction allowed in stage 3"
"""

import argparse
import re
from datetime import UTC, datetime

from ingest import config, db

ROMAN = {"i": 1, "ii": 2, "iii": 3, "iv": 4, "1": 1, "2": 2, "3": 3, "4": 4}
STAGE = re.compile(r"\bstage\s*[-–]?\s*(iv|iii|ii|i|[1-4])\b", re.I)
USER_TYPES = {
    "construction and demolition": ("construction", "demolition", "building", "c&d", "site"),
    "vehicles and transport": ("vehicle", "car", "truck", "diesel", "petrol", "bs", "bus",
                               "transport", "traffic", "drive", "driving", "commercial"),
    "schools and offices": ("school", "class", "office", "work from home", "wfh", "hybrid",
                            "employee", "student"),
    "industry and power": ("industry", "industrial", "factory", "generator", "dg set", "dg",
                           "power", "coal", "brick", "kiln", "fuel"),
    "roads and dust": ("road", "dust", "sweeping", "water sprinkling", "sprinkling"),
    "citizens": ("citizen", "people", "public", "resident", "should i", "can i", "me"),
}  # fmt: skip
NOW = re.compile(r"\b(now|current|currently|today|in force|which stage|what stage)\b", re.I)
AIR = re.compile(r"\b(air|aqi|pm ?2\.?5|pollution|smog)\b", re.I)
STOP = set("a an the is are was were be can i we you it in on of for to and or what which "
           "when how do does did allowed banned ban under stage grap rule rules there any "
           "about with at by from this that my me".split())  # fmt: skip
LABEL = (
    "Unofficial. Found by search in CAQM documents, not written by an AI; rules were "
    "machine-read from the PDF and each quote was found on its page. Check the PDF."
)


def parse(q: str) -> dict:
    ql = q.lower()
    m = STAGE.search(ql)
    users = [u for u, words in USER_TYPES.items()
             if any(re.search(rf"\b{re.escape(w)}", ql) for w in words)]  # fmt: skip
    city = next((c for c in config.RECEPTORS if c.lower() in ql), None)
    words = [w for w in re.findall(r"[a-z0-9]+", ql) if w not in STOP and len(w) > 1]
    return {"stage": ROMAN[m[1].lower()] if m else None,
            "users": [u for u in users if u != "citizens"] or users,
            "now": bool(NOW.search(ql)), "city": city, "air": bool(AIR.search(ql)),
            "words": words}  # fmt: skip


def _tsquery(words: list[str]) -> str | None:
    return " | ".join(words) if words else None


def current_schedule(conn) -> int | None:
    r = conn.execute(
        "SELECT d.doc_id FROM grap_document d WHERE d.kind = 'schedule' AND EXISTS ("
        "SELECT 1 FROM grap_restriction r WHERE r.doc_id = d.doc_id) "
        "ORDER BY d.issue_date DESC LIMIT 1").fetchone()  # fmt: skip
    return r[0] if r else None


def rules(conn, p: dict, limit: int = 6) -> list[dict]:
    doc = current_schedule(conn)
    if doc is None:
        return []
    ts = _tsquery(p["words"])
    rows = conn.execute(
        """
        SELECT r.stage, r.item, r.user_type, r.text, r.quote, r.page, d.url, d.title,
               d.issue_date,
               CASE WHEN %(ts)s::text IS NULL THEN 0 ELSE ts_rank(
                   to_tsvector('english', r.text || ' ' || r.quote),
                   to_tsquery('english', %(ts)s::text)) END AS rank
        FROM grap_restriction r JOIN grap_document d USING (doc_id)
        WHERE r.doc_id = %(doc)s AND r.verified
          AND (%(stage)s::int IS NULL OR r.stage <= %(stage)s)
          AND (cardinality(%(users)s::text[]) = 0 OR r.user_type = ANY(%(users)s))
        ORDER BY rank DESC, r.stage DESC, r.item
        LIMIT %(n)s
        """,
        {"ts": ts, "doc": doc, "stage": p["stage"], "users": p["users"], "n": limit},
    ).fetchall()
    out, top = [], max((r[-1] for r in rows), default=0)
    for stage, item, user, text, quote, page, url, title, day, rank in rows:
        if top and rank < 0.4 * top:
            continue  # much weaker match than the best one
        if p["words"] and not rank and not (p["stage"] or p["users"]):
            continue  # nothing matched and no filter narrowed it: not an answer
        out.append({"kind": "rule", "stage": stage, "item": item, "for": user, "text": text,
                    "quote": quote, "url": url, "page": page, "title": title,
                    "date": str(day)})  # fmt: skip
    return out


def pages(conn, p: dict, limit: int = 3) -> list[dict]:
    ts = _tsquery(p["words"])
    if not ts:
        return []
    rows = conn.execute(
        """
        SELECT d.title, d.url, g.page, d.issue_date, d.kind,
               ts_headline('english', g.text, to_tsquery('english', %(ts)s),
                           'MaxWords=40, MinWords=15, MaxFragments=1, StartSel=[[, StopSel=]]'),
               ts_rank(to_tsvector('english', g.text), to_tsquery('english', %(ts)s))
                 * (1 + 0.25 * (d.issue_date > now() - interval '400 days')::int) AS score
        FROM grap_page g JOIN grap_document d USING (doc_id)
        WHERE to_tsvector('english', g.text) @@ to_tsquery('english', %(ts)s)
        ORDER BY score DESC, d.issue_date DESC
        LIMIT %(n)s
        """,
        {"ts": ts, "n": limit},
    ).fetchall()
    return [{"kind": "page", "title": t, "url": u, "page": pg, "date": str(day), "doc_kind": k,
             "snippet": re.sub(r"\s+", " ", h).strip()}
            for t, u, pg, day, k, h, _ in rows]  # fmt: skip


def stage_now(conn) -> dict | None:
    from api import main as api

    try:
        g = api.grap_ahead()
    except Exception:  # noqa: BLE001 - no outlook yet
        return None
    c = g["current"] or {}
    return {
        "kind": "stage_now",
        "stage": c.get("stage"),
        "since": c.get("since"),
        "title": c.get("title"),
        "url": c.get("doc_url"),
        "page": c.get("page") or 1,
    }


def air_now(conn, city: str) -> dict:
    from model import city_air as ca

    a = ca.city_air(conn, city, datetime.now(UTC))
    top = (a["reference"] or a["low_cost"] or [None])[0]
    return {"kind": "air", "city": city, "worst": top, "fresh": a["coverage"]["fresh"],
            "thin": a["coverage"]["thin"], "source": a["source"]}  # fmt: skip


def ask(conn, q: str) -> dict:
    q = (q or "").strip()[:300]
    p = parse(q)
    items = []
    if p["now"] and ("grap" in q.lower() or p["stage"] is None) and not p["users"]:
        s = stage_now(conn)
        if s:
            items.append(s)
    if p["city"] and p["air"]:
        items.append(air_now(conn, p["city"]))
    air_only = p["city"] and p["air"] and not (p["stage"] or p["users"])
    gap = None
    if not air_only:
        found = rules(conn, p)
        items += found
        if p["stage"] and not any(r["stage"] == p["stage"] for r in found):
            gap = (
                f"No machine-read Stage {p['stage']} rule matched in the current schedule. "
                "That does NOT mean it is allowed: read the schedule pages below."
            )
        if gap or len(found) < 2:
            items += pages(conn, p)
    note = (
        f"Stage {p['stage']} rules listed here add to those of the lower stages, which "
        "stay in force."
        if p["stage"] and p["stage"] > 1
        else None
    )
    return {
        "items": items,
        "understood": {k: p[k] for k in ("stage", "users", "city")},
        "note": note,
        "gap": gap,
        "label": LABEL,
        "empty": None
        if items
        else "Nothing found. Try words from GRAP orders, e.g. "
        "'Stage III construction' or 'Stage IV trucks'.",
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("q")
    with db.connect() as conn:
        r = ask(conn, ap.parse_args().q)
    print(r["understood"])
    for i in r["items"][:6]:
        what = i.get("text") or i.get("snippet") or i.get("title") or i.get("city")
        print(f"- [{i['kind']}] {str(what)[:110]} (p. {i.get('page', '–')})")


if __name__ == "__main__":
    main()
