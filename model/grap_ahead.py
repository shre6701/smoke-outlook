"""GRAP Ahead (SPEC §6): chance that each GRAP stage is in force in Delhi-NCR 1-3 days ahead.
Unofficial: CAQM's Sub-Committee decides; this only forecasts what it is likely to decide.

    uv run python -m model.grap_ahead              # backtest, track record, today's outlook
    uv run python -m model.grap_ahead --refresh    # first fetch live inputs and new CAQM orders

Labels are the CAQM orders (Stage 4 extraction, hand fixes in grap_label_fixes.csv). Rules for
model vs baseline were fixed before fitting (DECISIONS.md, Stage 5).
"""

import argparse
import csv
import json
import sys
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from ingest import config, db

STAGES = (1, 2, 3, 4)
LEADS = (1, 2, 3)  # target day = run day + lead, IST calendar days
IST = timezone(timedelta(hours=5, minutes=30))
CITY = "Delhi"  # GRAP stages are set on Delhi's AQI
FIXES = Path(__file__).with_name("grap_label_fixes.csv")
DOC = config.ROOT / "docs" / "grap_ahead.md"
README = config.ROOT / "README.md"
MARK = ("<!-- grap-ahead:start -->", "<!-- grap-ahead:end -->")
L2 = 1.0
GAP_DAYS = 3  # training days this close to a left-out week are dropped (targets overlap)
N_BOOT = 2000
# CPCB National AQI, PM2.5 24-h sub-index (CPCB 2014, "National Air Quality Index"):
# 0-30 -> 0-50, 31-60 -> 51-100, 61-90 -> 101-200, 91-120 -> 201-300, 121-250 -> 301-400,
# 250+ -> 401-500. The upper end of the last band is not published as a number; 380 ug/m3 is
# the value common AQI calculators use (assumption, stated on the page).
AQI_PM = [0, 30, 60, 90, 120, 250, 380]
AQI_IX = [0, 50, 100, 200, 300, 400, 500]
STAGE_AQI = {1: 200, 2: 300, 3: 400, 4: 450}  # stage k when Delhi AQI is above this
STALE_H = {"gfs": 14, "fires": 24, "stations": 6, "cams": 24}  # same limits as ingest.status

SCHEMA = """
CREATE TABLE IF NOT EXISTS grap_outlook (
    issued_at   timestamptz NOT NULL,
    target_day  date NOT NULL,          -- IST calendar day
    lead_days   integer NOT NULL,
    stage       integer NOT NULL,       -- P(this stage or higher is in force)
    prob        real NOT NULL,
    method      text NOT NULL,          -- 'model' or the baseline that shipped
    PRIMARY KEY (issued_at, target_day, stage)
);
CREATE TABLE IF NOT EXISTS grap_outlook_run (
    issued_at   timestamptz PRIMARY KEY,
    method      text NOT NULL,
    stale       boolean NOT NULL,
    inputs      jsonb NOT NULL,         -- newest timestamp per input, feature values
    current     jsonb NOT NULL,         -- stage in force now, with the order PDF and page
    skill       jsonb NOT NULL          -- backtest summary shown next to the outlook
);
"""


# ---------------------------------------------------------------- labels: stage in force


def actions(conn) -> list[dict]:
    rows = conn.execute(
        "SELECT o.order_date, o.doc_id, o.page, d.url, o.action, o.stage, d.title"
        " FROM grap_order o JOIN grap_document d USING (doc_id)"
        " WHERE o.order_date IS NOT NULL ORDER BY o.order_date, o.doc_id, o.n"
    ).fetchall()
    keys = ("day", "doc_id", "page", "url", "action", "stage", "title")
    acts = [dict(zip(keys, r, strict=True)) for r in rows]
    with FIXES.open() as f:
        fixes = list(csv.DictReader(f))
    for fx in fixes:
        doc, act, st = int(fx["doc_id"]), fx["action"], int(fx["stage"])
        if fx["change"] == "drop":
            acts = [a for a in acts if (a["doc_id"], a["action"], a["stage"]) != (doc, act, st)]
        else:  # 'add': same order, an action the extraction missed
            src = next((a for a in acts if a["doc_id"] == doc), None)
            if src is not None:
                acts.append({**src, "action": act, "stage": st})
    return sorted(acts, key=lambda a: (a["day"], a["doc_id"], a["action"] == "invoke"))


def timeline(acts: list[dict]) -> list[tuple[date, int, dict]]:
    """(day, stage in force at the end of that day, last order that changed it)."""
    out, stage, src = [], 0, None
    for a in acts:
        k = a["stage"]
        new = max(stage, k) if a["action"] == "invoke" else min(stage, k - 1)
        if new != stage or src is None:
            src = a
        stage = new
        if out and out[-1][0] == a["day"]:
            out[-1] = (a["day"], stage, src)
        else:
            out.append((a["day"], stage, src))
    return out


def stage_on(tl, day: date) -> int:
    s = 0
    for d, st, _ in tl:
        if d > day:
            break
        s = st
    return s


def current(tl, day: date) -> dict:
    """Stage in force at the end of `day`, with the order that set it (PDF and page)."""
    s, src = 0, None
    for d, st, a in tl:
        if d > day:
            break
        s, src = st, a
    return {"stage": s, "since": str(src["day"]) if src else None,
            "doc_url": src["url"] if src else None, "page": src["page"] if src else None,
            "title": src["title"] if src else None,
            "change": f"{src['action']} Stage {src['stage']}" if src else None}  # fmt: skip


# ---------------------------------------------------------------- features


def aqi(pm25):
    return np.interp(pm25, AQI_PM, AQI_IX)


def stage_from_aqi(a) -> np.ndarray:
    a = np.asarray(a, dtype=float)
    return sum((a > STAGE_AQI[k]).astype(int) for k in STAGES)


def _ist_day(ts) -> date:
    return ts.astimezone(IST).date()


def _day_means(rows) -> dict[date, float]:
    acc: dict[date, list[float]] = {}
    for ts, v in rows:
        if v is not None and np.isfinite(v):
            acc.setdefault(_ist_day(ts), []).append(float(v))
    return {d: float(np.mean(v)) for d, v in acc.items()}


def _obs_24h(hourly: dict[datetime, float], t: datetime) -> float | None:
    vals = [v for h, v in hourly.items() if t - timedelta(hours=24) <= h < t]
    return float(np.mean(vals)) if len(vals) >= 12 else None


def backtest_frame(conn, tl) -> list[dict]:
    """One row per (hindcast run day, lead): features known at run time and the label."""
    runs = conn.execute("SELECT run_id, run_at FROM hindcast_run ORDER BY run_at").fetchall()
    sim: dict[int, list] = {}
    for run_id, valid, pm, vent in conn.execute(
        "SELECT run_id, valid_at, pm25_ugm3, vent_m2s FROM hindcast_hourly WHERE receptor = %s",
        (CITY,),
    ).fetchall():
        sim.setdefault(run_id, []).append((valid, pm, vent))
    cams = _day_means(conn.execute(
        "SELECT hour_utc, pm25_ugm3 FROM archive_cams_hourly WHERE receptor = %s", (CITY,)
    ).fetchall())  # fmt: skip
    obs = dict(conn.execute(
        "SELECT hour_utc, avg(pm25_ugm3) FROM archive_pm25_hourly a"
        " JOIN archive_station s USING (source, station_id)"
        " WHERE s.city = %s AND s.is_reference GROUP BY 1", (CITY,)
    ).fetchall())  # fmt: skip
    rows = []
    for run_id, run_at in runs:
        d = _ist_day(run_at)
        hours = sim.get(run_id, [])
        smoke = _day_means([(v, p) for v, p, _ in hours])
        vent = _day_means([(v, w) for v, _, w in hours])
        for h in LEADS:
            t = d + timedelta(days=h)
            rows.append({
                "run_day": d, "season": run_at.year, "lead": h, "target": t,
                "s_now": stage_on(tl, d - timedelta(days=1)), "obs": _obs_24h(obs, run_at),
                "cams": cams.get(t), "smoke": smoke.get(t), "vent": vent.get(t),
                "y": stage_on(tl, t),
            })  # fmt: skip
    return rows


# ---------------------------------------------------------------- model


def _x(rows: list[dict], k: int) -> np.ndarray:
    """Design row for 'stage >= k': stage intercepts, then the shared features."""
    s = np.array([r["s_now"] for r in rows], dtype=float)
    lead = np.array([r["lead"] for r in rows], dtype=float)
    at = (s >= k).astype(float)
    cols = [np.full(len(rows), float(k == j)) for j in STAGES]
    cols += [at, at * (lead - 2), (s - k) * (1 - at),
             np.log([max(r["obs"], 1.0) for r in rows]),
             np.log([max(r["cams"], 1.0) for r in rows]),
             np.log1p([r["smoke"] for r in rows]),
             np.log([max(r["vent"], 1.0) for r in rows]), lead - 2]  # fmt: skip
    return np.stack(cols, axis=1)


N_INTERCEPT = len(STAGES)


def _expand(rows):
    X = np.concatenate([_x(rows, k) for k in STAGES])
    y = np.concatenate([[float(r["y"] >= k) for r in rows] for k in STAGES])
    return X, y


def fit(rows) -> dict:
    X, y = _expand(rows)
    mu, sd = X.mean(0), X.std(0)
    mu[:N_INTERCEPT], sd[:N_INTERCEPT] = 0.0, 1.0
    sd[sd == 0] = 1.0
    Z = (X - mu) / sd
    pen = np.r_[np.zeros(N_INTERCEPT), np.ones(Z.shape[1] - N_INTERCEPT)] * L2
    w = np.zeros(Z.shape[1])
    for _ in range(100):  # Newton steps on the penalised log-likelihood
        p = 1 / (1 + np.exp(-Z @ w))
        g = Z.T @ (p - y) + pen * w
        H = (Z * (p * (1 - p))[:, None]).T @ Z + np.diag(pen + 1e-9)
        step = np.linalg.solve(H, g)
        w -= step
        if np.abs(step).max() < 1e-8:
            break
    return {"w": w, "mu": mu, "sd": sd}


def predict(m, rows) -> np.ndarray:
    """[row, stage] P(stage >= k), made non-increasing in k."""
    P = np.stack([1 / (1 + np.exp(-((_x(rows, k) - m["mu"]) / m["sd"]) @ m["w"]))
                  for k in STAGES], axis=1)  # fmt: skip
    return np.minimum.accumulate(P, axis=1)


def baselines(rows) -> dict[str, np.ndarray]:
    s = np.array([r["s_now"] for r in rows])
    c = stage_from_aqi(aqi(np.array([r["cams"] for r in rows])))
    return {
        "persistence": np.stack([(s >= k).astype(float) for k in STAGES], axis=1),
        "cams_aqi": np.stack([(c >= k).astype(float) for k in STAGES], axis=1),
    }


def _block(r) -> tuple[int, int]:
    return (r["season"], (r["run_day"] - date(r["season"], 10, 1)).days // 7)


def cross_validate(rows) -> np.ndarray:
    P = np.full((len(rows), len(STAGES)), np.nan)
    for b in sorted({_block(r) for r in rows}):
        test = [i for i, r in enumerate(rows) if _block(r) == b]
        days = [rows[i]["run_day"] for i in test]
        lo, hi = min(days) - timedelta(days=GAP_DAYS), max(days) + timedelta(days=GAP_DAYS)
        train = [r for r in rows if not (r["season"] == b[0] and lo <= r["run_day"] <= hi)]
        P[test] = predict(fit(train), [rows[i] for i in test])
    return P


# ---------------------------------------------------------------- scores


def _Y(rows) -> np.ndarray:
    return np.stack([[float(r["y"] >= k) for k in STAGES] for r in rows])


def scores(rows, preds: dict[str, np.ndarray]) -> dict:
    Y, lead = _Y(rows), np.array([r["lead"] for r in rows])
    blocks = np.array([hash(_block(r)) for r in rows])
    out = {}
    for name, P in preds.items():
        hit = (P >= 0.5) & (Y == 1)
        out[name] = {
            "brier": float(np.mean((P - Y) ** 2)),
            "brier_by_stage": {
                k: float(np.mean((P[:, i] - Y[:, i]) ** 2)) for i, k in enumerate(STAGES)
            },  # fmt: skip
            "brier_by_lead": {
                h: float(np.mean((P[lead == h] - Y[lead == h]) ** 2)) for h in LEADS
            },  # fmt: skip
            "table": {
                k: {
                    "hits": int(hit[:, i].sum()),
                    "misses": int(((P[:, i] < 0.5) & (Y[:, i] == 1)).sum()),
                    "false_alarms": int(((P[:, i] >= 0.5) & (Y[:, i] == 0)).sum()),
                    "days_in_force": int(Y[:, i].sum()),
                }
                for i, k in enumerate(STAGES)
            },  # fmt: skip
            "warning": warnings(rows, P),
            # plain-language accuracy: share of forecasts whose stage (>= 50%) was exactly right
            "exact_by_lead": {
                h: float(np.mean(((P[lead == h] >= 0.5).sum(1)) == Y[lead == h].sum(1)))
                for h in LEADS
            },
        }
    best = min((n for n in preds if n != "model"), key=lambda n: out[n]["brier"])
    rng = np.random.default_rng(0)
    ub = np.unique(blocks)
    se_m = ((preds["model"] - Y) ** 2).mean(axis=1)
    se_b = ((preds[best] - Y) ** 2).mean(axis=1)
    diffs = []
    for _ in range(N_BOOT):
        pick = rng.choice(ub, len(ub))
        idx = np.concatenate([np.flatnonzero(blocks == b) for b in pick])
        diffs.append(se_m[idx].mean() - se_b[idx].mean())
    lo, hi = np.percentile(diffs, [5, 95])
    ships = out["model"]["brier"] < out[best]["brier"] and hi < 0
    out["_decision"] = {"best_baseline": best, "diff": out["model"]["brier"] - out[best]["brier"],
                        "diff_90": [float(lo), float(hi)],
                        "ships": "model" if ships else best}  # fmt: skip
    out["_calibration"] = calibration(preds["model"], Y)
    return out


def warnings(rows, P) -> list[dict]:
    """Each day a stage was newly invoked: how many days ahead the forecast said >= 50%."""
    by = {(r["run_day"], r["lead"]): i for i, r in enumerate(rows)}
    days = sorted({r["target"] for r in rows})
    ys = {r["target"]: r["y"] for r in rows}
    prev = {r["target"]: stage_on_rows(rows, r["target"]) for r in rows}
    out = []
    for t in days:
        for i, k in enumerate(STAGES):
            if ys[t] >= k > prev[t]:
                ahead = [h for h in LEADS if (t - timedelta(days=h), h) in by
                         and P[by[(t - timedelta(days=h), h)], i] >= 0.5]  # fmt: skip
                out.append({"day": str(t), "stage": k, "warned_days_ahead": max(ahead, default=0)})
    return out


def stage_on_rows(rows, t):
    """Stage the day before t, from the labels already in the frame."""
    for r in rows:
        if r["target"] == t - timedelta(days=1):
            return r["y"]
    return 99  # unknown: never count as a new invocation


def calibration(P, Y) -> list[dict]:
    edges = [0, 0.1, 0.3, 0.5, 0.7, 0.9, 1.0001]
    p, y = P.ravel(), Y.ravel()
    out = []
    for a, b in zip(edges[:-1], edges[1:], strict=True):
        m = (p >= a) & (p < b)
        if m.any():
            out.append(
                {
                    "bin": f"{a:.1f}-{min(b, 1):.1f}",
                    "n": int(m.sum()),
                    "mean_p": float(p[m].mean()),
                    "observed": float(y[m].mean()),
                }
            )
    return out


# ---------------------------------------------------------------- today's outlook


def _age_h(now, ts) -> float | None:
    return None if ts is None else round((now - ts).total_seconds() / 3600, 1)


def live_inputs(conn, now: datetime) -> tuple[list[dict], dict]:
    from sim import hindcast

    lat, lon = config.RECEPTORS[CITY]
    hourly = dict(conn.execute(
        "SELECT date_trunc('hour', r.observed_at), avg(r.value) FROM station_reading r"
        " JOIN station s USING (source, station_id)"
        " WHERE r.parameter = 'pm25' AND s.is_reference AND r.published_at <= %s"
        " AND r.observed_at > %s - interval '24 hours'"
        " AND ST_DWithin(s.geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography,"
        " 30000) GROUP BY 1", (now, now, lon, lat)
    ).fetchall())  # fmt: skip
    cams = conn.execute(
        "SELECT observed_at, pm25_ugm3, published_at FROM cams_forecast WHERE receptor = %s"
        " AND published_at = (SELECT max(published_at) FROM cams_forecast"
        " WHERE receptor = %s AND published_at <= %s)", (CITY, CITY, now)
    ).fetchall()  # fmt: skip
    r = hindcast.simulate(conn, now)
    d = _ist_day(now)
    smoke = vent = {}
    if r is not None:
        j = r["receptors"].index(CITY)
        valid = [v.replace(tzinfo=UTC) if v.tzinfo is None else v for v in r["valid"]]
        smoke = _day_means(list(zip(valid, r["pm25"][:, j].tolist(), strict=True)))
        vent = _day_means(list(zip(valid, r["vent"][:, j].tolist(), strict=True)))
    cams_day = _day_means([(t, v) for t, v, _ in cams])
    newest_obs = max(hourly, default=None)
    meta = {
        "gfs_init": str(r["gfs_init"]) if r else None,
        "fires_published_max": str(r.get("fires_published_max")) if r else None,
        "stations_newest": str(newest_obs) if newest_obs else None,
        "cams_published": str(cams[0][2]) if cams else None,
        "age_h": {"gfs": _age_h(now, r["gfs_published"]) if r else None,
                  "fires": _age_h(now, r.get("fires_published_max")) if r else None,
                  "stations": _age_h(now, newest_obs),
                  "cams": _age_h(now, cams[0][2] if cams else None)},
    }  # fmt: skip
    rows = [{"run_day": d, "lead": h, "target": d + timedelta(days=h),
             "obs": _obs_24h(hourly, now), "cams": cams_day.get(d + timedelta(days=h)),
             "smoke": smoke.get(d + timedelta(days=h)), "vent": vent.get(d + timedelta(days=h))}
            for h in LEADS]  # fmt: skip
    return rows, meta


def orders_checked() -> datetime | None:
    """When the CAQM lists were last read (ingest.grap fetch writes candidates.json)."""
    from ingest.grap import DIR

    f = DIR / "candidates.json"
    return datetime.fromtimestamp(f.stat().st_mtime, UTC) if f.exists() else None


def persistence_rates(rows) -> dict[tuple[int, int, bool], float]:
    """Backtest frequency that stage k is in force `lead` days on, given whether it was in
    force yesterday. Shown as the probability of the persistence forecast (in sample)."""
    out = {}
    for k in STAGES:
        for h in LEADS:
            for at in (True, False):
                ys = [r["y"] >= k for r in rows if r["lead"] == h and (r["s_now"] >= k) == at]
                out[(k, h, at)] = float(np.mean(ys)) if ys else float(at)
    return out


def outlook(conn, rows_bt, tl, sc, now: datetime) -> dict:
    method = sc["_decision"]["ships"]
    rows, meta = live_inputs(conn, now)
    d = _ist_day(now)
    for r in rows:
        r["s_now"] = stage_on(tl, d - timedelta(days=1))
    missing = [k for k in ("obs", "cams", "smoke", "vent") for r in rows if r[k] is None]
    stale = bool(missing) or any(a is None or a > STALE_H[k] for k, a in meta["age_h"].items())
    if method == "persistence":  # needs only the orders: stale if the list was not checked
        meta["age_h"] = {"orders": _age_h(now, orders_checked())}
        stale = meta["age_h"]["orders"] is None or meta["age_h"]["orders"] > 24
        rates = persistence_rates(rows_bt)
        P = np.array([[rates[(k, r["lead"], r["s_now"] >= k)] for k in STAGES] for r in rows])
    elif method == "model":
        P = None if missing else predict(fit(rows_bt), rows)
    else:
        P = None if any(r["cams"] is None for r in rows) else baselines(rows)[method]
    meta["features"] = [{k: (str(v) if isinstance(v, date) else v) for k, v in r.items()}
                        for r in rows]  # fmt: skip
    meta["missing"] = sorted(set(missing))
    now_stage = current(tl, d)
    db_skill = {"method": method, "decision": sc["_decision"],
                "brier": {n: sc[n]["brier"] for n in sc if not n.startswith("_")},
                "table": sc[method]["table"], "brier_by_lead": sc[method]["brier_by_lead"],
                "exact_by_lead": sc[method]["exact_by_lead"],
                "warning": sc[method]["warning"], "n_days": len({r["run_day"] for r in rows_bt}),
                "doc": "docs/grap_ahead.md"}  # fmt: skip
    conn.execute(SCHEMA)
    conn.execute(
        "INSERT INTO grap_outlook_run VALUES (%s, %s, %s, %s, %s, %s)",
        (now, method, stale, json.dumps(meta, default=str), json.dumps(now_stage),
         json.dumps(db_skill, default=str)),
    )  # fmt: skip
    if P is not None:
        for r, p in zip(rows, P, strict=True):
            for k, pk in zip(STAGES, p, strict=True):
                conn.execute("INSERT INTO grap_outlook VALUES (%s, %s, %s, %s, %s, %s)",
                             (now, r["target"], r["lead"], k, float(pk), method))  # fmt: skip
    conn.commit()
    return {"method": method, "stale": stale, "current": now_stage, "P": P, "rows": rows,
            "meta": meta}  # fmt: skip


# ---------------------------------------------------------------- report


def _f(x, n=3):
    return "–" if x is None else f"{x:.{n}f}"


def report(rows, sc, tl) -> str:
    dec = sc["_decision"]
    names = [n for n in sc if not n.startswith("_")]
    label = {"model": "Model", "persistence": "Persistence", "cams_aqi": "CAMS-AQI threshold"}
    days = sorted({r["run_day"] for r in rows})
    L = [
        "# GRAP Ahead — track record (unofficial)", "",
        "Chance that each GRAP stage is in force in Delhi-NCR 1–3 days ahead. **Unofficial**: "
        "CAQM's Sub-Committee decides; this forecasts its orders from air quality, CAMS, "
        "simulated fire smoke and ventilation. Generated by `uv run python -m model.grap_ahead`.",
        "",
        f"- Backtest: {len(days)} run days (1 Oct – 30 Nov 2024 and 2025), leads 1–3 days, "
        f"{len(rows)} forecasts per stage. Labels: CAQM orders (PDF + page in the database; "
        f"{sum(1 for _ in open(FIXES)) - 1} hand fixes in `model/grap_label_fixes.csv`).",
        "- Model scores are out of sample: each week left out in turn, with a 3-day gap.",
        f"- **Shipped: {label[dec['ships']]}.** Rule fixed before fitting: the model ships only "
        "if it beats the best baseline on Brier score and the 90% week-block bootstrap interval "
        "of the difference is below 0. "
        f"Model − {label[dec['best_baseline']]}: {dec['diff']:+.3f} "
        f"(90%: {dec['diff_90'][0]:+.3f} to {dec['diff_90'][1]:+.3f}).",
        "",
        "## Brier score (lower is better; 0 = perfect)", "",
        "| Method | All | Stage I | Stage II | Stage III | Stage IV | 1 day | 2 days | 3 days |",
        "|---|---|---|---|---|---|---|---|---|",
    ]  # fmt: skip
    for n in names:
        s = sc[n]
        L.append(f"| {label[n]} | {_f(s['brier'])} | "
                 + " | ".join(_f(s["brier_by_stage"][k]) for k in STAGES) + " | "
                 + " | ".join(_f(s["brier_by_lead"][h]) for h in LEADS) + " |")  # fmt: skip
    L += [
        "",
        "## Hits, misses, false alarms (forecast ≥ 50%, all leads)",
        "",
        "| Method | Stage | Days in force | Hits | Misses | False alarms |",
        "|---|---|---|---|---|---|",
    ]
    for n in names:
        for k in STAGES:
            t = sc[n]["table"][k]
            L.append(f"| {label[n]} | {k} | {t['days_in_force']} | {t['hits']} | {t['misses']}"
                     f" | {t['false_alarms']} |")  # fmt: skip
    L += ["", "## Lead time: each newly invoked stage, days of warning (≥ 50%)", "",
          "| Day | Stage | " + " | ".join(label[n] for n in names) + " |",
          "|---|---|" + "---|" * len(names)]  # fmt: skip
    ev = {(w["day"], w["stage"]): {} for w in sc[names[0]]["warning"]}
    for n in names:
        for w in sc[n]["warning"]:
            ev[(w["day"], w["stage"])][n] = w["warned_days_ahead"]
    for (dd, k), v in sorted(ev.items()):
        L.append(f"| {dd} | {k} | " + " | ".join(str(v.get(n, "–")) for n in names) + " |")
    L += [
        "",
        "## Calibration of the model (all stages and leads)",
        "",
        "| Forecast | Forecasts | Mean forecast | Observed |",
        "|---|---|---|---|",
    ]
    for c in sc["_calibration"]:
        L.append(f"| {c['bin']} | {c['n']} | {c['mean_p']:.2f} | {c['observed']:.2f} |")
    L += ["", "## Limits", "",
          "- Two seasons, 122 days, and only 2–3 invocations per stage: the numbers move a lot "
          "with one more season. Stage IV was in force only in 2024.",
          "- Orders follow the 4 pm CPCB bulletin and IMD/IITM forecasts; some are pre-emptive "
          "or follow Supreme Court directions (Nov–Dec 2024). Neither is an input here.",
          "- Station PM2.5 is the XKDR archive (reprocessed CPCB) in the backtest and the live "
          "feed today. CAMS in the backtest is Open-Meteo history (same-day runs), which flatters "
          "the CAMS baseline.",
          "- CAMS-AQI uses PM2.5 only; the 250+ µg/m³ band is mapped to AQI 401–500 up to "
          "380 µg/m³ (assumption). Delhi AQI also uses PM10 and other pollutants.",
          "- Weather in the backtest is 3-hourly archive GFS; live is hourly.", ""]  # fmt: skip
    return "\n".join(L)


def readme_block(sc) -> str:
    dec = sc["_decision"]
    label = {
        "model": "the model",
        "persistence": "persistence (yesterday's stage stays)",
        "cams_aqi": "the CAMS-AQI threshold",
    }
    b = {n: sc[n]["brier"] for n in sc if not n.startswith("_")}
    return (
        f"{MARK[0]}\nShipped: **{label[dec['ships']]}** (unofficial). Backtest Oct–Nov "
        f"2024 and 2025, Brier score (lower is better): "
        + ", ".join(f"{n} {v:.3f}" for n, v in b.items())
        + f". Model − best baseline {dec['diff']:+.3f} (90%: {dec['diff_90'][0]:+.3f} to "
        f"{dec['diff_90'][1]:+.3f}). Full track record: `docs/grap_ahead.md`.\n{MARK[1]}"
    )


def update_readme(block: str) -> None:
    text = README.read_text()
    if MARK[0] in text:
        a, rest = text.split(MARK[0], 1)
        text = a + block + rest.split(MARK[1], 1)[1]
    else:
        text = text.rstrip() + "\n\n## GRAP Ahead (Stage 5, unofficial)\n\n" + block + "\n"
    README.write_text(text)


def refresh() -> None:
    import subprocess

    for cmd in (
        ["-m", "ingest.run"],
        ["-m", "ingest.grap", "fetch"],
        ["-m", "ingest.grap", "text"],
        ["-m", "ingest.grap", "ocr"],
        ["-m", "agent.grap_extract", "orders"],
    ):
        subprocess.run([sys.executable, *cmd], check=False)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--refresh", action="store_true", help="fetch live inputs + new orders first")
    ap.add_argument("--now", help="issue time (UTC, ISO), default now; for re-running a past day")
    a = ap.parse_args()
    if a.refresh:
        refresh()
    now = datetime.fromisoformat(a.now).replace(tzinfo=UTC) if a.now else datetime.now(UTC)
    with db.connect() as conn:
        tl = timeline(actions(conn))
        rows = [r for r in backtest_frame(conn, tl)
                if all(r[k] is not None for k in ("obs", "cams", "smoke", "vent"))]  # fmt: skip
        preds = {"model": cross_validate(rows), **baselines(rows)}
        sc = scores(rows, preds)
        DOC.write_text(report(rows, sc, tl))
        update_readme(readme_block(sc))
        o = outlook(conn, rows, tl, sc, now)
    dec = sc["_decision"]
    print(f"backtest {len(rows)} rows; Brier " + ", ".join(
        f"{n} {sc[n]['brier']:.3f}" for n in preds) + f"; ships {dec['ships']}")  # fmt: skip
    print(
        f"now: stage {o['current']['stage']} since {o['current']['since']}; "
        f"stale={o['stale']} missing={o['meta']['missing']}"
    )
    if o["P"] is not None:
        for r, p in zip(o["rows"], o["P"], strict=True):
            ps = zip(STAGES, p, strict=True)
            print(f"  {r['target']}: " + ", ".join(f"≥{k} {x:.2f}" for k, x in ps))
    return 0


if __name__ == "__main__":
    sys.exit(main())
