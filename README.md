# Smoke & GRAP Outlook (India)

Simulates where smoke from real fires goes over 72 hours using real forecast weather.
Outputs are simulated and unofficial. Spec: `docs/SPEC.md`. Status: `PROGRESS.md`.

## Quick start

```bash
cp .env.example .env        # then fill in the keys
uv sync
uv run pre-commit install
docker compose up -d        # Postgres + PostGIS
uv run pytest
```

## The map (Stage 2b)

```bash
uv run uvicorn api.main:app --port 8000    # then open http://localhost:8000
```

![Map on a laptop: fires, smoke particles, stations and the Delhi outlook panel](docs/img/map-desktop.png)

<img src="docs/img/map-phone.png" alt="Map on a phone" width="300">

Everything shown is simulated. Each city carries its result from the validation below (currently "not reliable here" for all four). Absolute smoke values are known to be too low.

### What burned (Stage 3b)

```bash
uv run python -m ingest.landcover    # once: ESA WorldCover 2021 class shares, ~40 s, 8 MB
```

Each fire cluster is labelled from the ground it was seen on and the season: "likely crop-residue burning" (most fire pixels on cropland, 15 Sep–15 Dec or Apr–May), "forest / scrub", "industrial (permanent hot spot)" (same spot on 10+ of 45 days; not simulated) or "unknown". The basis is shown with every label. A satellite shows what burned, not who lit it or why, so no fire is called deliberate and no person or farm is named. Crop fires use crop emission factors; forest / scrub fires use forest and grassland ones (Andreae 2019). Land cover: ESA WorldCover 10 m 2021 v200, © ESA WorldCover project / contains modified Copernicus Sentinel data (2021), CC BY 4.0.

Who each part is for:
- **Smoke map** — residents: where fire smoke is heading over the next 3 days. Businesses: plan outdoor work and deliveries around smoky hours. Officials: see which areas the plume is expected to cross.
- **Fire panel** — residents: what kind of fire it is and where its smoke goes. Businesses: whether a nearby fire is likely to affect their site. Officials: the label's basis, emission range and people reached.
- **Targeting table** (filter: crop fires only) — residents: which fires matter most for their city. Businesses: which fires to watch for supply routes and sites. Officials: the ranked list for field teams, by the same rule on both sides of every border.
- **Smoke source ledger** — residents: how much of their city's fire smoke comes from each Indian state and each neighbouring country. Businesses: background for planning, not for blame. Officials: shares with ranges for coordination between states.

## Validation (Stage 3)

The 2024 and 2025 burning seasons (1 Oct – 30 Nov) were replayed one day at a time, 122 runs, each using only the weather forecast and fires that had been published before the run. Full tables: [`docs/validation.md`](docs/validation.md).

**Re-score (18 Nov 2026), current model** (afternoon fires with the missed-fire factor, 5-day smoke, Lucknow added). Still weak: 0 of 4 cities pass in either season, on the total change or the weather-adjusted target. Best: Amritsar 2024 spike score 0.66 but rise match not clearly above zero; Delhi 2025 rise match 0.19 (90% range -0.04 to 0.38). Chandigarh 2025 rise match is below zero (-0.25). Adding the simulation to "tomorrow = today" changes the error by between 21% worse and 7% better. Simulated smoke is still 7–18× too low for Delhi and Chandigarh. CAMS (same-day, total PM2.5) does better: rise match 0.23–0.63, spike score ≥ 0.65 in 4 of 8 city-seasons. Checks on the low amounts: season dry matter burned in Indian Punjab and Haryana is about 4.6 Tg (2024) and 2.0 Tg (2025), against about 10 Tg a year in a published inventory, so emissions explain perhaps 2–5× of the gap; following smoke for 7 days instead of 5 adds only 0–16%. Scored against smoke tracers from the same stations (rules fixed first): 0 of 16 pass. Fine fraction (PM2.5 ÷ PM10) rise match is weakly positive in 5 of 8 (best Amritsar 2025, 0.30, spike score 0.59); weather-adjusted CO is mostly negative. Full tables: [`docs/validation.md`](docs/validation.md). The earlier tables below are kept for comparison.

**Earlier result (15 Nov 2026, earlier model, three cities): weak. The simulation does not yet tell which days PM2.5 will rise, in any of the three cities.** Receptors are Indian cities only; fires abroad are still simulated as sources. The map says "not reliable here" for all of them.

Scores for the first 24 hours after each run. Rise match = rank correlation between the simulated and the measured day-to-day change (1 = perfect, 0 = none). Spike score = how well a simulated rise picks out the biggest measured rises (1 = perfect, 0.5 = coin toss). "Useful" needed a spike score of 0.65 or more and a rise match clearly above zero; this rule was fixed before the results were seen.

| City | Season | Rise match | Spike score | CAMS spike score | Result |
|---|---|---|---|---|---|
| Delhi | 2024 | -0.04 | 0.48 | 0.51 | not reliable here |
| Delhi | 2025 | 0.17 | 0.58 | 0.57 | not reliable here |
| Chandigarh | 2024 | -0.07 | 0.44 | 0.55 | not reliable here |
| Chandigarh | 2025 | 0.14 | 0.58 | 0.67 | not reliable here |
| Amritsar | 2024 | 0.08 | 0.58 | 0.52 | not reliable here |
| Amritsar | 2025 | -0.15 | 0.36 | 0.68 | not reliable here |

| Region | Season | Rise match | Spike score | Cities useful |
|---|---|---|---|---|
| North (3 cities) | 2024 | -0.01 | 0.50 | 0 of 3 |
| North (3 cities) | 2025 | 0.05 | 0.50 | 0 of 3 |

What else the hindcasts show:
- **Season-long pattern is there.** Simulated smoke is higher on days with higher measured PM2.5 (rank correlation 0.42–0.75). But "tomorrow = today" does better (0.60–0.89), and adding the simulation to it changes the error by between 7% worse and 9% better: no reliable gain.
- **Amounts are far too low.** Simulated fire smoke averages 0.2–1.4 µg/m³ against 60–163 measured. Published DSS (IITM) season shares for Delhi are 15.5% (2024) and 4.9% (2025); ours unscaled is 0.8% in both, so emissions are low by a factor of roughly 6–20 and the model does not reproduce the drop from 2024 to 2025.
- **Ledger shares move.** For the same day, the share of a city's fire smoke from fires in Pakistan changed by 12–26 points (median) between the day-ahead and same-day forecast, and by 36–56 points on the worst tenth of days. The map shows this range next to each city.
- **CAMS** (same-day runs, total PM2.5) is shown for scale; it has an easier job and also misses the 0.65 bar in 4 of 6 city-seasons.
- Shares from fires abroad cannot be checked against stations in the source area, and smoke leaving India is not computed.

The model has fire smoke only, stations measure all pollution, and this model does not replace DSS. Likely causes of the weak result, to work on next: fires lit after the afternoon satellite pass are missed, emissions per fire are too low, and smoke older than 3 days is dropped.

```bash
uv run python -m sim.hindcast fetch 2024        # archive forecasts + fires (about 20 GB download per season)
uv run python -m sim.hindcast run 2024          # 61 daily runs, about 1¼ hours on 5 cores
uv run python -m ingest.openaq_archive 2024 2025 && uv run python -m ingest.xkdr_archive 2024
uv run python -m spark_jobs.station_archive     # needs Java 17+
uv run python -m sim.validate                   # report + numbers for the map
```

## GRAP orders and rules (Stage 4, unofficial)

Every CAQM GRAP order since Oct 2022 (95) and every GRAP schedule version (Aug 2022 to Sep 2026, 8),
read from caqm.nic.in into Postgres (`grap_document`, `grap_page`, `grap_order`, `grap_restriction`).
Each row keeps its source PDF link and page. This is an unofficial reading; the CAQM order is the authority.

```
uv run python -m ingest.grap fetch      # list + download (polite, 1.5 s between requests)
uv run python -m ingest.grap text       # embedded text per page
uv run python -m ingest.grap ocr        # local OCR for scanned pages (RapidOCR, see ingest/grap_ocr.py)
uv run python -m agent.grap_extract orders
uv run python -m agent.grap_extract schedules
```

- Extraction: a plain OpenAI-compatible client (`agent/llm.py`; provider only from `LLM_*` env vars,
  default NVIDIA Nemotron 3.5 Lightning, trial use, public documents only). Replies cached by input hash.
- Check: every field must come with a quote, and the quote must be on the cited page (≥90% fuzzy
  match, allowing OCR noise). Anything that fails, or an AQI equal to a stage bound, goes to
  `data/grap/review.csv` (95 rows).
- **Accuracy, hand-checked on 20 random orders not used to tune the prompt** (`docs/handcheck_grap_orders.csv`):
  order date 20/20, stage and invoke/revoke 18/20 (both misses flagged for review), effective time
  20/20 (none stated, left empty), AQI cited 11/16 (stage thresholds read as values). The first draw
  of 20, used to fix the prompt, is in `docs/handcheck_grap_orders_v1.csv` (16/20 stage and action).
- Schedules: 407 actions by stage, user type and agency, 346 with a verified quote. Not
  hand-checked yet; some stages are incomplete (Jul 2023 Stage IV, Oct 2023 Stage III, Sep 2024 Stage IV).

## GRAP Ahead (Stage 5, unofficial)

Chance that each GRAP stage is in force in Delhi-NCR 1, 2 and 3 days ahead, next to the stage in force now and the CAQM order (PDF and page) that set it. CAQM's Sub-Committee decides; this is unofficial.

```bash
uv run python -m model.grap_ahead              # backtest + docs/grap_ahead.md + this block + today's outlook
uv run python -m model.grap_ahead --refresh    # first: live inputs (ingest.run) and new CAQM orders
```

- Labels: stage in force from the extracted orders, hand fixes in `model/grap_label_fixes.csv`.
- Compared: a cumulative-logit model (stage yesterday, last-24 h station PM2.5, CAMS, simulated fire smoke, ventilation) against persistence and a CAMS-AQI threshold. The rule for which one ships was fixed before fitting (DECISIONS.md).
- The map shows it under the **GRAP** button in the header (`/api/grap-ahead`).

<!-- grap-ahead:start -->
Shipped: **persistence (yesterday's stage stays)** (unofficial). Backtest Oct–Nov 2024 and 2025, Brier score (lower is better): model 0.055, persistence 0.050, cams_aqi 0.324. Model − best baseline +0.005 (90%: -0.017 to +0.034). Full track record: `docs/grap_ahead.md`.
<!-- grap-ahead:end -->

## Live inputs (Stage 1)

```bash
uv run python -m ingest.run      # GFS, FIRMS, stations, CAMS, boundaries -> Postgres
uv run python -m ingest.status   # rows, newest timestamp, STALE flags per source
```

The first ingest downloads about 3 GB of weather (10 min); later runs take seconds unless a new cycle is out.

Then the simulation (Stage 2; 6.4 min measured on 28 Nov 2026 with 5-day smoke):

```bash
uv run python -m sim.run         # 72 h smoke forecast: grid + cluster-to-city contribution table
```

`uv run python -m sim.fire_forecast` prints the backtest behind the what-if for future fires.

Output is simulated and not yet validated; absolute values are known to be too low (see `PROGRESS.md`).

For ingest, add `--every 60` to repeat hourly. Sources without a key (for example `DATAGOV_API_KEY`) are skipped, not failed.

Optional services: `docker compose --profile kafka up -d`, `docker compose --profile airflow up -d`.
On Windows, keep the repo inside the WSL2 filesystem (not `/mnt/c`).
