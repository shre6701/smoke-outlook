"""Stage 6: daily brief, written only from computed numbers (SPEC §2, §8).

    facts -> draft (LLM) -> check -> (fix -> check)* -> store       (LangGraph)

- facts:  measured PM2.5 per city (stations), worst station, GRAP stage in force with its order
          and the outlook, fire-smoke trend with its skill verdict, data freshness. All from
          our own tables; nothing from the open web.
- check:  deterministic. Every number in the text must be one of the facts' numbers; the text
          must say "unofficial" and "simulated"; no blame words. Failing after MAX_FIX rounds,
          the brief falls back to a fixed template built from the same facts.
Only public, computed numbers go to the LLM (no user data).

    uv run python -m agent.brief            # write today's brief (prints English)
"""

import argparse
import json
import re
from datetime import UTC, datetime, timedelta
from typing import TypedDict

from agent import graph as ag
from agent import llm
from ingest import config, db

MAX_FIX = 2
ROMAN = {0: "none", 1: "I", 2: "II", 3: "III", 4: "IV"}
BLAME = re.compile(r"\b(blame|fault|culprit|responsible for|caused by farmers|guilty)\b", re.I)
NUM = re.compile(r"\d+(?:\.\d+)?")
SCHEMA = """
CREATE TABLE IF NOT EXISTS daily_brief (
    issued_at timestamptz PRIMARY KEY,
    facts     jsonb NOT NULL,
    en        text NOT NULL,
    hi        text NOT NULL,
    method    text NOT NULL,      -- llm | template
    problems  jsonb NOT NULL      -- checker problems left (template used if any)
);
"""
PROMPT = """You write a short daily air-quality brief for residents of North Indian cities.
Use ONLY the facts in the JSON below. Return JSON only: {"en": "...", "hi": "..."}
("hi" = the same brief in simple Hindi, Devanagari script, digits written 0-9).
Rules:
- 90 to 160 words each. Plain words. No headings, no lists.
- Every number you write must appear in the facts, exactly. Do not compute new numbers.
- Say the GRAP part is unofficial, and that fire smoke is simulated. Give the skill verdict
  for the smoke forecast as stated ("not reliable here" means: do not plan around it).
- Name places only as given. No blame on any state, country or group.
- Advice only from the band guidance given in the facts.
- If any freshness entry has "stale": true, say which data is out of date."""


def _smoke_trend(d: dict) -> str:
    t0 = datetime.fromisoformat(d["started_at"].replace("Z", "+00:00"))
    ts = [datetime.fromisoformat(t.replace("Z", "+00:00")) for t in d["times"]]
    now = next((i for i, t in enumerate(ts) if t >= t0), 0)
    nxt, prev = d["pm25"][now : now + 25], d["pm25"][max(0, now - 24) : now]
    a, b = (sum(nxt) / len(nxt) if nxt else 0), (sum(prev) / len(prev) if prev else 0)
    top = max(d.get("high") or [0])
    if top <= 0 or max(a, b) < 0.02 * top:
        return "almost no fire smoke"
    if a > 1.25 * b:
        return "more fire smoke than the last 24 hours"
    if a < 0.8 * b:
        return "less fire smoke than the last 24 hours"
    return "about the same fire smoke as the last 24 hours"


def facts(conn, now: datetime | None = None) -> dict:
    from api import main as api
    from model import city_air as ca
    from sim.engine import Receptor
    from sim.run import observed_now

    now = now or datetime.now(UTC)
    run = api.run_row(conn)
    out = {"date": (now + timedelta(hours=5, minutes=30)).strftime("%-d %B %Y"),
           "cities": [], "grap": None, "freshness": []}  # fmt: skip
    for name in config.RECEPTORS:
        air = ca.city_air(conn, name, now)
        ref = air["reference"] or air["low_cost"]
        vals = sorted(s["pm25"] for s in ref)
        city = {"city": name, "stations_reporting": len(ref),
                "station_kind": "reference monitors" if air["reference"] else
                "low-cost sensors" if ref else "none: no recent reading, so no advice"}  # fmt: skip
        if vals:
            # Same number as the city card: median of all readings in the box, last 6 h.
            obs = observed_now(conn, now, Receptor(name, *config.RECEPTORS[name]),
                               window_h=config.STALE_HOURS["stations_in"])  # fmt: skip
            med = round(obs[0]) if obs else round(vals[len(vals) // 2])
            b = ca.band(med)
            city |= {"median_pm25_ugm3": med, "band": b["name"], "guidance": b["en"],
                     "guidance_hi": b["hi"], "worst_station": ref[0]["name"],
                     "worst_pm25_ugm3": round(ref[0]["pm25"]),
                     "worst_band": ref[0]["band"]["name"]}  # fmt: skip
        try:
            r = api.receptor(run["run_id"], name)
            city["fire_smoke_next_24h"] = _smoke_trend(r)
            city["smoke_forecast_skill"] = (r.get("skill") or {}).get("verdict", "not checked")
        except Exception:  # noqa: BLE001 - no run for this city: say nothing about smoke
            pass
        out["cities"].append(city)
    try:
        g = api.grap_ahead()
        c = g["current"] or {}
        out["grap"] = {
            "region": "Delhi-NCR", "stage_in_force": f"Stage {ROMAN.get(c.get('stage'), '?')}",
            "since": c.get("since"), "order": c.get("title"), "unofficial": True,
            "chance_next_days": [{"day": d["day"], **{f"stage_{ROMAN[k]}_or_higher_pct":
                                  round(100 * v) for k, v in d["p"].items()}} for d in g["days"]],
            "method": "the stage in force usually stays (no model beat this in past seasons)"
            if g["method"] == "persistence" else g["method"],
        }  # fmt: skip
    except Exception:  # noqa: BLE001 - no outlook yet
        pass
    with db.connect() as c2:
        out["freshness"] = [{"source": f["source"], "hours_old": f["age_h"], "stale": f["stale"]}
                            for f in api.freshness(c2)]  # fmt: skip
    out["fire_smoke_label"] = "simulated"
    return out


def numbers(obj) -> set[str]:
    """Every number written anywhere in the facts, as text, plus integer roundings."""
    found = set(NUM.findall(json.dumps(obj, ensure_ascii=False)))
    return found | {str(round(float(x))) for x in found} | {"2.5"}  # "PM2.5" itself


def check_text(text: str, allowed: set[str]) -> list[str]:
    probs = [f"number {n} is not in the facts" for n in NUM.findall(text) if n not in allowed]
    return probs


def problems(f: dict, br: dict) -> list[str]:
    allowed, out = numbers(f), []
    for lang in ("en", "hi"):
        t = br.get(lang) or ""
        if not t.strip():
            out.append(f"{lang}: empty")
            continue
        out += [f"{lang}: {p}" for p in check_text(t, allowed)]
        if BLAME.search(t):
            out.append(f"{lang}: blame wording")
    en = (br.get("en") or "").lower()
    if f.get("grap") and "unofficial" not in en:
        out.append("en: must say the GRAP part is unofficial")
    if f.get("grap") and f["grap"]["stage_in_force"].lower() not in en:
        out.append(f"en: must say {f['grap']['stage_in_force']} is in force in Delhi-NCR")
    stale = [x["source"] for x in f.get("freshness", []) if x.get("stale")]
    if stale and not any(w in en for w in ("out of date", "stale", "old")):
        out.append(f"en: say this data is out of date: {', '.join(stale)}")
    if "pm" in en and "µg/m³" not in en:
        out.append("en: write PM2.5 values with the unit µg/m³")
    if "simulated" not in en:
        out.append("en: must say fire smoke is simulated")
    return out


def template(f: dict) -> dict:
    """Fixed wording from the same facts: used when the LLM draft fails the check."""
    en, hi = [f"Air quality brief, {f['date']}."], [f"वायु गुणवत्ता सार, {f['date']}।"]
    for c in f["cities"]:
        if "median_pm25_ugm3" in c:
            en.append(
                f"{c['city']}: measured PM2.5 about {c['median_pm25_ugm3']} µg/m³ "
                f"({c['band']}); worst at {c['worst_station']}, {c['worst_pm25_ugm3']}. "
                f"{c['guidance']}"
            )
            hi.append(
                f"{c['city']}: मापा गया PM2.5 लगभग {c['median_pm25_ugm3']} µg/m³ "
                f"({c['band']}); सबसे ज़्यादा {c['worst_station']} पर, "
                f"{c['worst_pm25_ugm3']}। {c['guidance_hi']}"
            )
        else:
            en.append(f"{c['city']}: no recent station reading.")
            hi.append(f"{c['city']}: हाल की कोई स्टेशन रीडिंग नहीं।")
    if f.get("grap"):
        g = f["grap"]
        en.append(
            f"GRAP in Delhi-NCR (unofficial): {g['stage_in_force']} in force since {g['since']}."
        )
        hi.append(f"दिल्ली-NCR में GRAP (अनौपचारिक): {g['since']} से {g['stage_in_force']} लागू।")
    en.append("Fire smoke is simulated; check the skill shown per city before relying on it.")
    hi.append("आग का धुआँ सिम्युलेटेड है; भरोसा करने से पहले हर शहर की सटीकता देखें।")
    return {"en": " ".join(en), "hi": " ".join(hi)}  # fmt: skip


class State(TypedDict, total=False):
    facts: dict
    brief: dict
    problems: list[str]
    tries: int


def _msgs(s: State) -> list[dict]:
    return [{"role": "system", "content": PROMPT},
            {"role": "user", "content": json.dumps(s["facts"], ensure_ascii=False)}]  # fmt: skip


def draft(s: State) -> State:
    return {"brief": llm.parse_json(ag._chat(_msgs(s))), "tries": 0}


def check(s: State) -> State:
    return {"problems": problems(s["facts"], s["brief"])}


def fix(s: State) -> State:
    msgs = _msgs(s) + [
        {"role": "assistant", "content": json.dumps(s["brief"], ensure_ascii=False)},
        {"role": "user", "content": "A checker found these problems:\n- "
         + "\n- ".join(s["problems"]) + "\nReturn the corrected JSON. Remove any number that "
         "is not in the facts."},
    ]  # fmt: skip
    return {"brief": llm.parse_json(ag._chat(msgs)), "tries": s["tries"] + 1}


def build():
    from langgraph.graph import END, START, StateGraph

    g = StateGraph(State)
    g.add_node("draft", draft)
    g.add_node("check", check)
    g.add_node("fix", fix)
    g.add_edge(START, "draft")
    g.add_edge("draft", "check")
    g.add_edge("fix", "check")
    g.add_conditional_edges(
        "check", lambda s: "fix" if s["problems"] and s["tries"] < MAX_FIX else "end",
        {"fix": "fix", "end": END})  # fmt: skip
    return g.compile()


def write(conn, now: datetime | None = None) -> dict:
    now = now or datetime.now(UTC)
    f = facts(conn, now)
    s = build().invoke({"facts": f})
    left = s["problems"]
    brief, method = (template(f), "template") if left else (s["brief"], "llm")
    conn.execute(SCHEMA)
    conn.execute(
        "INSERT INTO daily_brief VALUES (%s, %s, %s, %s, %s, %s)",
        (now, json.dumps(f, ensure_ascii=False), brief["en"], brief["hi"], method,
         json.dumps(left, ensure_ascii=False)),
    )  # fmt: skip
    conn.commit()
    return {"issued_at": now.isoformat(), "method": method, "problems": left, **brief}


def main() -> None:
    argparse.ArgumentParser(description=__doc__).parse_args()
    with db.connect() as conn:
        b = write(conn)
    print(f"method: {b['method']}; problems left: {len(b['problems'])}\n\n{b['en']}")


if __name__ == "__main__":
    main()
