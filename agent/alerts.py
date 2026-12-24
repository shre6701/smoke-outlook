"""Stage 6: GRAP web push alerts (EN/HI) with a minimal in-app profile.

    uv run python -m agent.alerts --keys     # once: make VAPID keys, add them to .env
    uv run python -m agent.alerts            # alert everyone not yet told of the stage now
    uv run python -m agent.alerts --dry-run  # show the messages, send nothing

Trigger: the GRAP stage in force in Delhi-NCR changes (a new CAQM order, read and approved by
agent.graph). GRAP Ahead ships "stage stays" (it did not beat it in the backtest), so it cannot
warn before CAQM orders; alerts say so instead of guessing.

Profile = user type + language, kept with the browser's push subscription. No name, email,
phone or location. Subscription endpoints are never logged; logs hold counts only.
Every alert: stage and order PDF + page, a schedule rule for that user type with PDF + page,
the outlook's probability and its backtest accuracy, and the word "unofficial".
"""

import argparse
import json
import logging
import os
from datetime import UTC, datetime, timedelta, timezone

from ingest import db

log = logging.getLogger("alerts")
IST = timezone(timedelta(hours=5, minutes=30))
ROMAN = {0: "none", 1: "I", 2: "II", 3: "III", 4: "IV"}
LANGS = ("en", "hi")
USER_TYPES = ("citizens", "construction and demolition", "vehicles and transport",
              "schools and offices", "industry and power", "roads and dust")  # fmt: skip
RULE_CHARS = 120  # push bodies are cut on small screens; the app shows the full rule
OUTLOOK_OLD_DAYS = 2  # older outlook than this is shown with its date and marked out of date

SCHEMA = """
CREATE TABLE IF NOT EXISTS push_sub (
    endpoint   text PRIMARY KEY,
    p256dh     text NOT NULL,
    auth       text NOT NULL,
    user_type  text NOT NULL,
    lang       text NOT NULL CHECK (lang IN ('en', 'hi')),
    created    timestamptz NOT NULL DEFAULT now(),
    last_key   text                          -- the stage change this browser was last told of
);
CREATE TABLE IF NOT EXISTS alert_log (
    sent_at    timestamptz NOT NULL DEFAULT now(),
    key        text NOT NULL,
    n_sent     integer NOT NULL,
    n_failed   integer NOT NULL,
    n_removed  integer NOT NULL
);
"""

HI_USER = {"citizens": "नागरिक", "construction and demolition": "निर्माण और तोड़-फोड़",
           "vehicles and transport": "वाहन और परिवहन", "schools and offices": "स्कूल और दफ़्तर",
           "industry and power": "उद्योग और बिजली", "roads and dust": "सड़क और धूल"}  # fmt: skip


def setup(conn) -> None:
    conn.execute(SCHEMA)


# ---------------------------------------------------------------- what to say


def state(conn, today=None) -> dict:
    """Stage in force now (from approved CAQM orders) + latest outlook and its accuracy."""
    from model import grap_ahead as ga

    today = today or datetime.now(IST).date()
    cur = ga.current(ga.timeline(ga.actions(conn)), today)
    try:
        run = conn.execute(
            "SELECT issued_at, method, skill FROM grap_outlook_run ORDER BY issued_at DESC LIMIT 1"
        ).fetchone()
    except Exception:  # noqa: BLE001 - outlook table not made yet
        conn.rollback()
        run = None
    out = {"stage": cur["stage"], "since": cur["since"], "change": cur["change"],
           "url": cur["doc_url"], "page": cur["page"] or 1, "title": cur["title"],
           "key": f"{cur['since']}|{cur['stage']}", "outlook": None}  # fmt: skip
    if run:
        issued, method, skill = run
        nxt = conn.execute(
            "SELECT target_day, prob FROM grap_outlook WHERE issued_at = %s AND lead_days = 1"
            " AND stage = %s", (issued, min(cur["stage"] + 1, 4))).fetchone()  # fmt: skip
        stay = conn.execute(
            "SELECT prob FROM grap_outlook WHERE issued_at = %s AND lead_days = 1 AND stage = %s",
            (issued, max(cur["stage"], 1))).fetchone()  # fmt: skip
        out["outlook"] = {
            "issued_at": issued, "method": method,
            "old": datetime.now(UTC) - issued > timedelta(days=OUTLOOK_OLD_DAYS),
            "day": str(nxt[0]) if nxt else None,
            "p_higher": float(nxt[1]) if nxt and cur["stage"] < 4 else None,
            "p_stay": float(stay[0]) if stay else None,
            "exact_1d": (skill or {}).get("exact_by_lead", {}).get("1"),
            "n_days": (skill or {}).get("n_days"),
        }  # fmt: skip
    return out


def rule_for(conn, stage: int, user_type: str) -> tuple[dict | None, int]:
    """Top verified schedule rule for this user type at stage <= the stage in force, and how many
    there are in all."""
    from agent import qa

    if stage < 1:
        return None, 0
    rules = qa.rules(conn, {"stage": stage, "users": [user_type], "words": []}, limit=50)
    return (rules[0] if rules else None), len(rules)


def _pct(p) -> str:
    return "–" if p is None else f"{round(p * 100)}%"


def message(s: dict, rule: dict | None, n_rules: int, user_type: str, lang: str) -> dict:
    """Title + body for one user type and language. Fixed wording (no LLM): every number and
    source comes from `s` and `rule`."""
    st = ROMAN[s["stage"]]
    o = s["outlook"] or {}
    ch = (s["change"] or "").split()
    lifted = ROMAN[int(ch[-1])] if ch and ch[0] == "revoke" else None
    since = s["since"] or "–"
    pdf = f"{s['url']}#page={s['page']}" if s["url"] else None
    acc = _pct(o.get("exact_1d"))
    when = o["issued_at"].astimezone(IST).date().isoformat() if o.get("issued_at") else "–"
    text = (
        (
            rule["text"]
            if len(rule["text"]) <= RULE_CHARS
            else rule["text"][: RULE_CHARS - 1].rsplit(" ", 1)[0] + "…"
        )
        if rule
        else ""
    )
    if lang == "hi":
        title = (
            f"GRAP चरण {st} लागू, दिल्ली-एनसीआर (अनौपचारिक)"
            if s["stage"]
            else "दिल्ली-एनसीआर में कोई GRAP चरण लागू नहीं (अनौपचारिक)"
        )
        head = (f"{since} से CAQM आदेश (PDF पृ. {s['page']})"
                + (f", चरण {lifted} हटाया गया" if lifted else "") + "।")  # fmt: skip
        you = (f" {HI_USER[user_type]} के लिए {n_rules} नियम"
               f" (GRAP सूची पृ. {rule['page']} आदि, ऐप में देखें)।"
               if rule else f" {HI_USER[user_type]} के लिए सूची में कोई नियम नहीं मिला; इसका मतलब"
               " छूट नहीं है।")  # fmt: skip
        if o.get("p_higher") is not None:
            nxt = f" कल चरण {ROMAN[s['stage'] + 1]}+ की संभावना {_pct(o['p_higher'])}"
        else:
            nxt = f" कल यही चरण रहने की संभावना {_pct(o.get('p_stay'))}"
        tail = (f"; पिछले {o.get('n_days', '–')} दिनों में 1 दिन पहले {acc} सही"
                f" (पूर्वानुमान {when}{', पुराना' if o.get('old') else ''})।"
                " यह CAQM के आदेश से पहले चेतावनी नहीं दे सकता। अनौपचारिक।")  # fmt: skip
    else:
        title = (
            f"GRAP Stage {st} in force, Delhi-NCR (unofficial)"
            if s["stage"]
            else "No GRAP stage in force, Delhi-NCR (unofficial)"
        )
        head = (f"CAQM order {since} (PDF p. {s['page']})"
                + (f", Stage {lifted} lifted" if lifted else "") + ".")  # fmt: skip
        you = (f" For {user_type}: {text} (GRAP schedule p. {rule['page']}"
               f"{f'; {n_rules - 1} more in the app' if n_rules > 1 else ''})."
               if rule else f" No schedule rule found for {user_type}; that does NOT mean it is"
               " allowed.")  # fmt: skip
        if o.get("p_higher") is not None:
            nxt = f" Chance of Stage {ROMAN[s['stage'] + 1]}+ tomorrow: {_pct(o['p_higher'])}"
        else:
            nxt = f" Chance this stage stays tomorrow: {_pct(o.get('p_stay'))}"
        tail = (f"; right {acc} of {o.get('n_days', '–')} past days 1 day ahead"
                f" (outlook {when}{', out of date' if o.get('old') else ''})."
                " It cannot warn before CAQM orders. Unofficial.")  # fmt: skip
    if not o:
        tail = " No outlook yet." + (" अनौपचारिक।" if lang == "hi" else " Unofficial.")
        nxt = ""
    return {"title": title, "body": head + you + nxt + tail, "url": "./#grap",
            "pdf": pdf, "rule_pdf": f"{rule['url']}#page={rule['page']}" if rule else None,
            "key": s["key"]}  # fmt: skip


# ---------------------------------------------------------------- sending


def vapid() -> dict | None:
    priv, pub = os.getenv("VAPID_PRIVATE_KEY"), os.getenv("VAPID_PUBLIC_KEY")
    sub = os.getenv("VAPID_SUBJECT")
    if not (priv and pub and sub):
        return None
    return {"private": priv, "public": pub, "subject": sub}


def push(sub: dict, payload: dict, keys: dict) -> int:
    """Send one push. Returns the HTTP status (0 on a network error)."""
    from pywebpush import WebPushException, webpush

    try:
        r = webpush(
            subscription_info={"endpoint": sub["endpoint"],
                               "keys": {"p256dh": sub["p256dh"], "auth": sub["auth"]}},
            data=json.dumps(payload, ensure_ascii=False), vapid_private_key=keys["private"],
            vapid_claims={"sub": keys["subject"]}, ttl=12 * 3600,
        )  # fmt: skip
        return r.status_code
    except WebPushException as e:
        return e.response.status_code if e.response is not None else 0


def send_one(conn, endpoint: str, s: dict, keys: dict) -> int:
    row = conn.execute("SELECT endpoint, p256dh, auth, user_type, lang FROM push_sub"
                       " WHERE endpoint = %s", (endpoint,)).fetchone()  # fmt: skip
    if row is None:
        return 404
    sub = dict(zip(("endpoint", "p256dh", "auth", "user_type", "lang"), row, strict=True))
    rule, n = rule_for(conn, s["stage"], sub["user_type"])
    code = push(sub, message(s, rule, n, sub["user_type"], sub["lang"]), keys)
    if code in (404, 410):  # the browser dropped this subscription
        conn.execute("DELETE FROM push_sub WHERE endpoint = %s", (endpoint,))
    elif 200 <= code < 300:
        conn.execute("UPDATE push_sub SET last_key = %s WHERE endpoint = %s", (s["key"], endpoint))
    conn.commit()
    return code


def run(conn, dry_run: bool = False, sender=None) -> dict:
    """Tell every subscriber not yet told of the stage in force now."""
    setup(conn)
    s = state(conn)
    subs = conn.execute(
        "SELECT endpoint, p256dh, auth, user_type, lang FROM push_sub"
        " WHERE last_key IS DISTINCT FROM %s", (s["key"],)).fetchall()  # fmt: skip
    keys = vapid()
    if not dry_run and keys is None:
        raise SystemExit("VAPID keys not set: run uv run python -m agent.alerts --keys")
    sender = sender or push
    msgs, sent, failed, removed = {}, 0, 0, 0
    for ep, p256, auth, user, lang in subs:
        if (user, lang) not in msgs:
            rule, n = rule_for(conn, s["stage"], user)
            msgs[(user, lang)] = message(s, rule, n, user, lang)
        if dry_run:
            continue
        sub = {"endpoint": ep, "p256dh": p256, "auth": auth}
        code = sender(sub, msgs[(user, lang)], keys)
        if 200 <= code < 300:
            sent += 1
            conn.execute("UPDATE push_sub SET last_key = %s WHERE endpoint = %s", (s["key"], ep))
        elif code in (404, 410):
            removed += 1
            conn.execute("DELETE FROM push_sub WHERE endpoint = %s", (ep,))
        else:
            failed += 1
    if not dry_run and subs:
        conn.execute("INSERT INTO alert_log (key, n_sent, n_failed, n_removed)"
                     " VALUES (%s, %s, %s, %s)", (s["key"], sent, failed, removed))  # fmt: skip
    conn.commit()
    log.info("stage %s since %s: %d to tell, %d sent, %d failed, %d removed",
             s["stage"], s["since"], len(subs), sent, failed, removed)  # fmt: skip
    return {"state": s, "messages": msgs, "to_tell": len(subs), "sent": sent, "failed": failed,
            "removed": removed}  # fmt: skip


def make_keys() -> None:
    import base64

    from cryptography.hazmat.primitives import serialization
    from py_vapid import Vapid

    v = Vapid()
    v.generate_keys()
    raw = v.public_key.public_bytes(serialization.Encoding.X962,
                                    serialization.PublicFormat.UncompressedPoint)  # fmt: skip
    pub = base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
    num = v.private_key.private_numbers().private_value.to_bytes(32, "big")
    priv = base64.urlsafe_b64encode(num).rstrip(b"=").decode()
    print("Add to .env (keep the private key secret):")
    print(f"VAPID_PUBLIC_KEY={pub}\nVAPID_PRIVATE_KEY={priv}\nVAPID_SUBJECT=mailto:<your contact>")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--keys", action="store_true", help="make VAPID keys")
    ap.add_argument("--dry-run", action="store_true", help="print the messages, send nothing")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if a.keys:
        make_keys()
        return
    with db.connect() as conn:
        r = run(conn, dry_run=a.dry_run)
    for (user, lang), m in r["messages"].items():
        print(f"[{lang} | {user}] {m['title']}\n  {m['body']}\n  order: {m['pdf']}")


if __name__ == "__main__":
    main()
