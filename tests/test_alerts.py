"""Stage 6: GRAP web push alerts — wording rules and sending (fake push service)."""

from datetime import UTC, datetime, timedelta

import pytest

from agent import alerts

STATE = {
    "stage": 2, "since": "2026-11-17", "change": "revoke Stage 3", "url": "https://x/o.pdf",
    "page": 1, "title": "Order", "key": "2026-11-17|2",
    "outlook": {"issued_at": datetime.now(UTC) - timedelta(days=5), "method": "persistence",
                "old": True, "day": "2026-12-25", "p_higher": 0.04, "p_stay": 0.97,
                "exact_1d": 0.869, "n_days": 122},
}  # fmt: skip
RULE = {"stage": 2, "text": "Stop " + "dust " * 60, "page": 9, "url": "https://x/s.pdf"}


@pytest.mark.parametrize("lang", alerts.LANGS)
def test_every_alert_cites_and_hedges(lang):
    m = alerts.message(STATE, RULE, 6, "construction and demolition", lang)
    body = m["body"]
    assert ("unofficial" in (m["title"] + body).lower()) or ("अनौपचारिक" in body)
    assert "4%" in body and "87%" in body and "122" in body  # probability + accuracy
    assert ("p. 1" in body or "पृ. 1" in body) and ("p. 9" in body or "पृ. 9" in body)
    assert m["pdf"] == "https://x/o.pdf#page=1" and m["rule_pdf"] == "https://x/s.pdf#page=9"
    assert "III" in body  # the lifted stage, read from the order's change
    assert len(body) < 450


def test_no_rule_is_not_permission():
    m = alerts.message(STATE, None, 0, "schools and offices", "en")
    assert "does NOT mean it is allowed" in m["body"]
    assert "छूट नहीं" in alerts.message(STATE, None, 0, "schools and offices", "hi")["body"]


def test_stage_four_shows_chance_it_stays():
    s = {**STATE, "stage": 4, "change": "invoke Stage 4",
         "outlook": {**STATE["outlook"], "p_higher": None}}  # fmt: skip
    b = alerts.message(s, RULE, 1, "citizens", "en")["body"]
    assert "stays tomorrow: 97%" in b and "lifted" not in b


def test_send_once_and_drop_dead_subscriptions(testdb, monkeypatch):
    monkeypatch.setattr(alerts, "state", lambda conn: STATE)
    monkeypatch.setattr(alerts, "rule_for", lambda conn, st, u: (RULE, 1))
    monkeypatch.setattr(alerts, "vapid", lambda: {"private": "k", "public": "p", "subject": "s"})
    with testdb() as conn:
        alerts.setup(conn)
        for ep, user, lang in [("https://push/a", "citizens", "en"),
                               ("https://push/gone", "citizens", "hi")]:  # fmt: skip
            conn.execute("INSERT INTO push_sub (endpoint, p256dh, auth, user_type, lang)"
                         " VALUES (%s, 'k', 'a', %s, %s)", (ep, user, lang))  # fmt: skip
        sent = []

        def fake(sub, msg, keys):
            sent.append((sub["endpoint"], msg["title"]))
            return 410 if sub["endpoint"].endswith("gone") else 201

        r = alerts.run(conn, sender=fake)
        assert (r["sent"], r["removed"], r["failed"]) == (1, 1, 0)
        assert conn.execute("SELECT count(*) FROM push_sub").fetchone()[0] == 1
        again = alerts.run(conn, sender=fake)  # same stage: nobody is told twice
        assert again["to_tell"] == 0 and len(sent) == 2
        log = conn.execute("SELECT key, n_sent, n_removed FROM alert_log").fetchall()
        assert log == [("2026-11-17|2", 1, 1)]  # counts only, no endpoints
