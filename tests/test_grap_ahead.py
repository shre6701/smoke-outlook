"""Stage 5: stage-in-force labels, AQI bands, model fit and the ship rule's inputs."""

from datetime import date, timedelta

import numpy as np

from model import grap_ahead as g


def _a(day, action, stage, doc=1):
    return {"day": day, "doc_id": doc, "page": 1, "url": "u", "action": action, "stage": stage,
            "title": "t"}  # fmt: skip


def test_timeline_invoke_revoke_and_same_day():
    acts = [_a(date(2024, 10, 14), "invoke", 1), _a(date(2024, 10, 21), "invoke", 2),
            _a(date(2024, 11, 17), "invoke", 4), _a(date(2024, 11, 20), "invoke", 3),
            _a(date(2024, 12, 5), "revoke", 4),
            _a(date(2024, 12, 5), "revoke", 3, doc=2)]  # fmt: skip
    tl = g.timeline(acts)
    assert g.stage_on(tl, date(2024, 10, 13)) == 0
    assert g.stage_on(tl, date(2024, 10, 30)) == 2
    assert g.stage_on(tl, date(2024, 11, 22)) == 4  # invoking a lower stage changes nothing
    assert g.stage_on(tl, date(2024, 12, 5)) == 2  # both revocations on one day
    cur = g.current(tl, date(2024, 11, 25))
    assert cur["stage"] == 4 and cur["since"] == "2024-11-17"


def test_aqi_bands_match_cpcb_pm25_breakpoints():
    assert g.aqi(90) == 200 and g.aqi(120) == 300 and g.aqi(250) == 400
    assert list(g.stage_from_aqi(g.aqi(np.array([50, 100, 200, 260, 400])))) == [0, 1, 2, 3, 4]


def _rows(n=60, seed=0):
    rng = np.random.default_rng(seed)
    rows = []
    for i in range(n):
        obs = float(rng.uniform(40, 400))
        s = int(g.stage_from_aqi(g.aqi(obs)))
        for h in g.LEADS:
            rows.append({"run_day": date(2024, 10, 1) + timedelta(days=i), "season": 2024,
                         "lead": h, "target": date(2024, 10, 1) + timedelta(days=i + h),
                         "s_now": s, "obs": obs, "cams": obs / 2, "smoke": obs / 10,
                         "vent": 2000.0, "y": s})  # fmt: skip
    return rows


def test_fit_gives_ordered_probabilities_and_learns_persistence():
    rows = _rows()
    P = g.predict(g.fit(rows), rows)
    assert np.all(np.diff(P, axis=1) <= 1e-12)  # P(>= k) never rises with k
    Y = g._Y(rows)
    assert np.mean((P - Y) ** 2) < 0.05


def test_persistence_rates_are_backtest_frequencies():
    rows = _rows()
    r = g.persistence_rates(rows)
    assert r[(1, 1, True)] == 1.0 and r[(1, 1, False)] == 0.0  # labels equal s_now here
