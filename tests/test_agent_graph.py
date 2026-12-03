"""Stage 6: LangGraph order reader — checker rules, fix loop and human approval (no LLM calls)."""

import json

from agent import graph as ag

PAGES = {1: "Sub: Revocation of actions under Stage-I of GRAP. The AQI of Delhi was 185 today."}
TITLE = "Order dated 01.05.2025 - Revocation of actions under Stage-I (Poor Air Quality)"
GOOD = {"order_date": "2025-05-01", "aqi": 185, "aqi_page": 1,
        "aqi_quote": "The AQI of Delhi was 185 today",
        "actions": [{"stage": 1, "action": "revoke", "page": 1,
                     "quote": "Revocation of actions under Stage-I of GRAP"}]}  # fmt: skip


def _state(out):
    return {"doc_id": 1, "title": TITLE, "url": "u", "pages": PAGES, "out": out, "tries": 0}


def test_title_action():
    assert ag.title_action(TITLE) == (1, "revoke")
    assert ag.title_action("Order for Implementation of Actions under Stage-III of GRAP") == (
        3,
        "invoke",
    )
    assert ag.title_action("Corrigendum to the order") is None


def test_checker_flags_missing_action_bad_quote_and_bound_aqi():
    assert ag.problems(_state(GOOD)) == []
    p = ag.problems(_state({**GOOD, "actions": []}))
    assert any("title says" in x for x in p)
    bad = {**GOOD, "aqi": 401, "aqi_quote": "The AQI of Delhi was 185 today"}
    assert any("bound" in x for x in ag.problems(_state(bad)))
    q = {
        **GOOD,
        "actions": [{**GOOD["actions"][0], "quote": "words that are not on the page at all"}],
    }
    assert any("not on page" in x for x in ag.problems(_state(q)))


def test_fix_loop_corrects_then_stops(monkeypatch):
    replies = iter([json.dumps({**GOOD, "actions": []}), json.dumps(GOOD)])
    monkeypatch.setattr(ag, "_chat", lambda msgs: next(replies))
    s = ag.build(False).invoke({"doc_id": 1, "title": TITLE, "url": "u", "pages": PAGES})
    assert s["problems"] == [] and s["tries"] == 1


def test_fix_loop_gives_up_after_max_rounds(monkeypatch):
    monkeypatch.setattr(ag, "_chat", lambda msgs: json.dumps({**GOOD, "actions": []}))
    s = ag.build(False).invoke({"doc_id": 1, "title": TITLE, "url": "u", "pages": PAGES})
    assert s["tries"] == ag.MAX_FIX and s["problems"]


def test_approval_interrupt_waits_for_a_person(monkeypatch):
    from langgraph.types import Command

    monkeypatch.setattr(ag, "_chat", lambda msgs: json.dumps(GOOD))
    g, cfg = ag.build(True), {"configurable": {"thread_id": "t"}}
    r = g.invoke({"doc_id": 1, "title": TITLE, "url": "u", "pages": PAGES}, cfg)
    assert r["__interrupt__"][0].value["actions"] == "Stage 1 revoke"
    assert g.invoke(Command(resume="n"), cfg)["approved"] is False
