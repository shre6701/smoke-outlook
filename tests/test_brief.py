"""Stage 6: daily brief checker and fallback (no LLM calls, no database)."""

import json

from agent import brief as br

FACTS = {
    "date": "3 December 2026",
    "cities": [{"city": "Delhi", "median_pm25_ugm3": 151, "band": "Very poor",
                "guidance": "Avoid outdoor exercise.", "guidance_hi": "बाहर कसरत न करें।",
                "worst_station": "Sirifort", "worst_pm25_ugm3": 280, "worst_band": "Severe",
                "stations_reporting": 59, "station_kind": "reference monitors"}],
    "grap": {"stage_in_force": "Stage II", "since": "2026-11-17", "unofficial": True},
    "fire_smoke_label": "simulated", "freshness": [],
}  # fmt: skip
GOOD = {"en": "Delhi is very poor at 151 µg/m³; worst at Sirifort, 280 µg/m³. Stage II is in "
              "force in Delhi-NCR (unofficial). Fire smoke is simulated.",
        "hi": "दिल्ली 151 µg/m³। Stage II लागू (अनौपचारिक)।"}  # fmt: skip


def test_good_brief_passes():
    assert br.problems(FACTS, GOOD) == []


def test_invented_number_is_caught():
    bad = {**GOOD, "en": GOOD["en"] + " About 40% of it is from fires."}
    assert any("40" in p for p in br.problems(FACTS, bad))


def test_missing_stage_unofficial_blame_and_empty_hindi():
    p = br.problems(FACTS, {"en": "Delhi 151 µg/m³. Fire smoke is simulated. Farmers are to "
                                  "blame.", "hi": ""})  # fmt: skip
    joined = " ".join(p)
    assert "unofficial" in joined and "Stage II" in joined and "blame" in joined
    assert "hi: empty" in p


def test_fallback_loop_uses_template(monkeypatch):
    monkeypatch.setattr(br.ag, "_chat", lambda msgs: json.dumps({"en": "999 bad", "hi": "999"}))
    s = br.build().invoke({"facts": FACTS})
    assert s["problems"] and s["tries"] == br.MAX_FIX
    t = br.template(FACTS)
    assert br.check_text(t["en"], br.numbers(FACTS)) == []
    assert "Stage II" in t["en"] and "unofficial" in t["en"]
