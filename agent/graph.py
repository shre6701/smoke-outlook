"""Stage 6: the GRAP order reader rebuilt as a LangGraph agent (ChatNVIDIA), SPEC §8.

    read -> check -> (fix -> check)* -> approve (human) -> store

- read:   the Stage 4 prompt, unchanged, so the comparison measures the loop and not the prompt.
- check:  deterministic. Every quote must be on its page; an AQI equal to a stage bound is
          probably a threshold; an order whose title says it invokes or revokes a stage but
          returned no action is suspicious.
- fix:    the model sees its own JSON and the list of problems, and corrects or drops fields
          (at most MAX_FIX rounds). Anything still failing goes to the review CSV.
- approve: new orders are stored only after a person says yes (LangGraph interrupt).

Provider from env only (LLM_BASE_URL, LLM_MODEL, LLM_API_KEY / NVIDIA_API_KEY). Public CAQM
documents only; no user data goes to the trial endpoint. Replies are cached on disk.

    uv run python -m agent.graph --new          # read new orders, ask before storing each
"""

import argparse
import hashlib
import json
import re
from typing import TypedDict

from agent import grap_extract as gx
from agent import llm

MAX_FIX = 2
TITLE = re.compile(r"\b(implementation|invocation|revocation|revoking|invoking)\b"
                   r".*?stage\s*[-–]?\s*"
                   r"(IV|III|II|I)\b", re.I)  # fmt: skip


class State(TypedDict, total=False):
    doc_id: int
    title: str
    url: str
    pages: dict[int, str]
    out: dict
    problems: list[str]
    tries: int
    approved: bool


def _chat(messages: list[dict]) -> str:
    """ChatNVIDIA call, JSON reply, cached like agent.llm (engine-tagged key)."""
    base, model, key = llm.settings()
    body = {"engine": "langgraph", "model": model, "messages": messages}
    h = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    path = llm.CACHE / f"{h}.json"
    if path.exists():
        return json.loads(path.read_text())["reply"]
    from langchain_nvidia_ai_endpoints import ChatNVIDIA

    chat = ChatNVIDIA(
        model=model, base_url=base, api_key=key, temperature=0.0, max_tokens=4000
    ).bind(  # fmt: skip
        response_format={"type": "json_object"},
        chat_template_kwargs={"enable_thinking": False},
    )
    reply = chat.invoke([(m["role"], m["content"]) for m in messages]).content
    if not str(reply).strip():
        raise RuntimeError("empty reply")
    llm.CACHE.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"model": model, "reply": reply}))
    return reply


def _first_messages(s: State) -> list[dict]:
    return [
        {"role": "system", "content": gx.ORDER_PROMPT},
        {"role": "user", "content": f"Title: {s['title']}\n\n{gx._render(s['pages'], s['pages'])}"},
    ]


def read(s: State) -> State:
    return {"out": llm.parse_json(_chat(_first_messages(s))), "tries": 0}


def title_action(title: str) -> tuple[int, str] | None:
    m = TITLE.search(title or "")
    if not m:
        return None
    return gx.ROMAN[m[2].upper()], "revoke" if m[1].lower().startswith("revo") else "invoke"


def problems(s: State) -> list[str]:
    out, pages = s["out"], s["pages"]
    found = []
    for n, a in enumerate(out.get("actions") or [], 1):
        if a.get("stage") not in (1, 2, 3, 4) or a.get("action") not in ("invoke", "revoke"):
            found.append(f"action {n}: stage must be 1-4 and action invoke or revoke")
        if gx.locate(a.get("quote"), pages, a.get("page")) is None:
            found.append(f"action {n}: the quote is not on page {a.get('page')}; copy the exact "
                         "words from the page")  # fmt: skip
    if out.get("aqi") is not None:
        if gx.locate(out.get("aqi_quote"), pages, out.get("aqi_page")) is None:
            found.append("aqi: the quote is not on the cited page; copy exact words or use null")
        elif gx._int(out.get("aqi")) in gx.AQI_BOUNDS:
            found.append(f"aqi: {out.get('aqi')} is a stage or category bound; give an AQI the "
                         "order reports as measured or forecast, or null")  # fmt: skip
    t = title_action(s["title"])
    if t and not out.get("actions"):
        found.append(f"actions: the title says this order is about Stage {t[0]} ({t[1]}); "
                     "check the pages again for that action")  # fmt: skip
    return found


def check(s: State) -> State:
    return {"problems": problems(s)}


def fix(s: State) -> State:
    msgs = _first_messages(s) + [
        {"role": "assistant", "content": json.dumps(s["out"], ensure_ascii=False)},
        {"role": "user", "content": "A checker found these problems:\n- "
         + "\n- ".join(s["problems"]) + "\nReturn the corrected JSON in the same format. "
         "Drop a field (null) rather than guess."},
    ]  # fmt: skip
    return {"out": llm.parse_json(_chat(msgs)), "tries": s["tries"] + 1}


def approve(s: State) -> State:
    from langgraph.types import interrupt

    acts = ", ".join(
        f"Stage {a.get('stage')} {a.get('action')}" for a in s["out"].get("actions") or []
    )
    answer = interrupt({"doc_id": s["doc_id"], "title": s["title"], "url": s["url"],
                        "actions": acts or "none", "aqi": s["out"].get("aqi"),
                        "problems": s["problems"]})  # fmt: skip
    return {"approved": str(answer).strip().lower() in ("y", "yes")}


def _after_check(s: State) -> str:
    return "fix" if s["problems"] and s["tries"] < MAX_FIX else "done"


def build(with_approval: bool):
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.graph import END, START, StateGraph

    g = StateGraph(State)
    g.add_node("read", read)
    g.add_node("check", check)
    g.add_node("fix", fix)
    g.add_edge(START, "read")
    g.add_edge("read", "check")
    g.add_edge("fix", "check")
    if with_approval:
        g.add_node("approve", approve)
        g.add_conditional_edges("check", _after_check, {"fix": "fix", "done": "approve"})
        g.add_edge("approve", END)
        return g.compile(checkpointer=InMemorySaver())
    g.add_conditional_edges("check", _after_check, {"fix": "fix", "done": END})
    return g.compile()


def run_one(conn, doc_id: int) -> State:
    title, url = conn.execute("SELECT title, url FROM grap_document WHERE doc_id = %s",
                              (doc_id,)).fetchone()  # fmt: skip
    return build(False).invoke({"doc_id": doc_id, "title": title, "url": url,
                                "pages": gx._pages(conn, doc_id)})  # fmt: skip


def store(conn, s: State) -> None:
    """Same rows as the Stage 4 reader; fields that failed the check are not 'verified'."""
    out, pages = s["out"], s["pages"]
    aqi_ok = not any(p.startswith("aqi") for p in s["problems"])
    for n, a in enumerate(out.get("actions") or [], 1):
        page = gx.locate(a.get("quote"), pages, a.get("page"))
        stage = a.get("stage") if a.get("stage") in (1, 2, 3, 4) else None
        action = a.get("action") if a.get("action") in ("invoke", "revoke") else None
        conn.execute(
            "INSERT INTO grap_order VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)"
            " ON CONFLICT DO NOTHING",
            (s["doc_id"], n, gx._date(out.get("order_date")), gx._ts(a.get("effective")), stage,
             action, gx._int(out.get("aqi")) if aqi_ok else None, out.get("basis"),
             out.get("reason"), page or gx._int(a.get("page")), a.get("quote"),
             page is not None and aqi_ok and stage is not None and action is not None),
        )  # fmt: skip
    gx._review(
        [
            {
                "doc_id": s["doc_id"],
                "table": "grap_order",
                "field": p.split(":")[0],
                "value": "",
                "page": "",
                "why": p,
                "url": s["url"],
            }
            for p in s["problems"]
        ]
    )
    conn.commit()


def ingest_new(conn, ask=input) -> str:
    """Read orders not yet in grap_order; store each only after a person approves it."""
    from langgraph.types import Command

    conn.execute(gx.SCHEMA)
    docs = conn.execute(
        "SELECT d.doc_id, d.title, d.url FROM grap_document d WHERE d.kind = 'order'"
        " AND d.text_chars > 0 AND NOT EXISTS (SELECT 1 FROM grap_order o"
        " WHERE o.doc_id = d.doc_id) ORDER BY d.issue_date").fetchall()  # fmt: skip
    graph, kept = build(True), 0
    for doc_id, title, url in docs:
        cfg = {"configurable": {"thread_id": str(doc_id)}}
        res = graph.invoke({"doc_id": doc_id, "title": title, "url": url,
                            "pages": gx._pages(conn, doc_id)}, cfg)  # fmt: skip
        q = res["__interrupt__"][0].value
        print(f"\n{q['title']}\n  {q['url']}\n  actions: {q['actions']}  AQI: {q['aqi']}")
        for p in q["problems"]:
            print(f"  ! {p}")
        s = graph.invoke(Command(resume=ask("Store this? [y/N] ")), cfg)
        if s.get("approved"):
            store(conn, s)
            kept += 1
    return f"{len(docs)} new orders read, {kept} stored after approval"


def main() -> None:
    from ingest import db

    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--new", action="store_true", help="read new orders (asks before storing)")
    args = ap.parse_args()
    if args.new:
        with db.connect() as conn:
            print(ingest_new(conn))


if __name__ == "__main__":
    main()
