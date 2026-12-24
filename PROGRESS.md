# Progress

Target machine: Windows + WSL2, 16 GB RAM, no GPU, 20-50 GB free disk.

## Scope change (15 Nov 2026)
- Project is now India-centric: Indian receptors only, inflow ledger by Indian state and neighbouring country, regions phased North → East → West/South. See SPEC §0 and DECISIONS.md.
- **Code ported (branch `india-centric`):** Lahore is no longer a receptor; stations abroad are not ingested; the ledger API and map panel split each city's smoke by Indian state and neighbouring country, with an "inflow only" note; targeting ranks by exposure in Indian cities; validation reports per city and per region (North). Old Lahore rows in an existing database are ignored, not deleted.
- **Result docs:** Lahore rows removed from README and `docs/validation.md` by hand; summary ranges recomputed from the Indian-city rows. Nothing was re-run. README map screenshots still show the old four-city view.
- **Thin:** no Postgres on this laptop session (Docker not reachable from WSL), so 33 database tests were skipped; ruff, the JS syntax check and the 40 tests that need no database pass. Run `uv run pytest` with Docker up before merging.
- **Not done yet:** Lucknow (domain to 82°E, station archive, hindcasts). Hindcast ledger rows are stored per country only, so the "how much a share moves" figure is still the Pakistan-fire share, not per state.
- **Next:** improve the model and re-score (list under Stage 3). This needs Docker, the keys in `.env` (FIRMS, OpenAQ, XKDR) and a full re-run of the 122 hindcasts (about 12 h), because the hindcast database was built in a cloud session and is not on this laptop. Lucknow can join that re-run at little extra cost.

## Stage 0 — Setup (done)

**Works**
- `docker compose up -d` starts Postgres 16 + PostGIS 3.4 (healthy; `airflow` database also created).
- Optional profiles start and respond: `--profile kafka` (single-node KRaft), `--profile airflow` (standalone, port 8080).
- `uv sync`, `uv run pytest` (4 tests pass, incl. a PostGIS connection test), ruff, pre-commit hooks.
- `.env.example` with every key and its sign-up link.

**Thin**
- All checks were run in a Linux cloud container, not on the WSL2 laptop. Run the README quick start there once.
- Airflow is `standalone` mode (dev only). No DAGs yet.
- Folders are empty placeholders.

**Risks to plan around**
- Disk (20-50 GB): Docker images already take about 4 GB with Airflow. Two-season hindcast in Stage 3 must keep only subset GRIB fields for the v1 domain and delete raw files after use.
- RAM (16 GB): don't run Kafka + Airflow + simulation together under WSL2; set a WSL memory cap if Windows gets slow.

## Stage 1 — Live inputs (done, 2026-11-14)

**Works** (run on the WSL2 laptop, real data)
- One command: `uv run python -m ingest.run` (about 2.5 min for a new GFS cycle, seconds otherwise). `--every 60` repeats it hourly so station readings build a history. Each source runs alone; a failure or missing key never stops the others.
- `uv run python -m ingest.status`: rows, newest timestamp, age and ok / STALE / EMPTY per source; exit code 1 if a required source is stale.
- GFS: latest complete cycle from `noaa-gfs-bdp-pds`, byte-range subset (U/V at 925/850/700 hPa and 10 m, HPBL, 2 m TMP), 0–72 h hourly (73 times), cropped to the v1 domain + 1°, saved as `data/gfs/*.nc` with a catalogue row in `gfs_cycle`.
- FIRMS VIIRS NOAA-20 + NOAA-21 NRT (last 2 days) → `fire_detection` (PostGIS points, FRP).
- Stations via OpenAQ v3 → `station`, `station_reading`; reference vs low-cost labelled. First run: India 148 reference + 43 low-cost reporting, Pakistan 190 low-cost.
- CAMS PM2.5 for the 4 receptors via Open-Meteo → `cams_forecast` (every fetch kept).
- Every table has `observed_at`, `published_at`, `published_basis`, `ingested_at`. Re-running adds no duplicates.
- data.gov.in is optional: no `DATAGOV_API_KEY` → "skipped", shown as SKIPPED in status.

**Thin**
- data.gov.in code is written from the published record layout but never run (site down, no key). Its values are stored "as published" until the unit is checked.
- CPCB's own feed: `airquality.cpcb.gov.in` and `cpcb.nic.in` time out from this network, so no CPCB-direct fetcher was built. India live data is CPCB as mirrored by OpenAQ (fresh today, but it was stale in Oct 2026).
- Pakistan: no reference monitor is reporting on OpenAQ right now (low-cost only). Punjab EPA is not used: the site refuses scripted access and its terms could not be read.
- `published_at` is a real source time only for GFS (S3 Last-Modified). For FIRMS, stations and CAMS it is the time we first fetched the row.
- GFS: 2 m TMP only (no temperature on pressure levels).
- OpenAQ's latest-values listing repeats some entries across pages (705 listed, about 430 distinct); duplicates are dropped by key. Readings are now keyed by sensor id.
- No real scheduler: `--every 60` is a plain loop in a terminal (Airflow is v3). No dbt tests yet.
- uv was missing on the laptop; installed with `pip install --user uv` (needs `~/.local/bin` on PATH). Docker Desktop must be started first.

**Next**
- When data.gov.in is back: add `DATAGOV_API_KEY`, run `uv run python -m ingest.run --only datagov`, check the unit.

## Stage 2 — Simulation engine (done, 2026-11-14)

**Works** (live run on the laptop, real fires and real forecast winds)
- One command: `uv run python -m sim.run`. First run: 659 detections → 292 clusters, 100,000 particles, 2 forecast-cycle members, **73 s** (budget 10 min). Runtime is stored in `sim_run.runtime_s`.
- Forward 72 h from the fire clusters of the last 24 h: hourly gridded fire-smoke PM2.5 (0.1°, 80×100) in `data/sim/*.nc`.
- Contribution table: `sim_contribution` (cluster × receptor × hour × member); `sim_cluster` (centre, FRP, emission); view `sim_receptor_outlook` with low/high range.
- Backward run from the 4 receptors: footprint per receptor (where its air comes from), in the same NetCDF.
- Uncertainty: low/high emission factor × neighbouring forecast cycles (`ingest.run` now also keeps the previous cycle).
- Physics tests first, 12 of them: zero wind, uniform wind, boundary-layer cap, night residual layer, deposition decay, mass/volume, downwind-only contribution, backward footprint upwind, weather stitching.
- Point-in-time: a run uses only fires and GFS cycles with `published_at` before its start.

**Thin**
- **Absolute values are far too low**: peak fire smoke at the receptors is about 0.1 µg/m³, against tens to hundreds observed in this season. Cause is emissions, not transport: 33 t PM2.5/day from satellite FRP with "1 detection = 1 hour of burning". Small, short crop fires are mostly missed between satellite passes. **Shares and rankings are usable; absolute µg/m³ are not** until Stage 3 fits a scale factor against observations.
- Only fires already seen are released (no "same fires again tomorrow"), so days 2–3 are under-supplied.
- Wind level heights use the standard atmosphere as height above ground: fine on the plains, wrong in the hills. No terrain.
- No wet deposition (no rain field ingested), no chemistry (secondary particles ignored).
- Horizontal mixing (1000 m²/s) and the 1-hour burn are assumptions, not cited values. The dry-deposition and Andreae (2019) numbers should be checked against the sources before publishing.
- 65% of particles leave the weather grid within 72 h (domain + 1° is small); returning smoke is lost.
- Backward run ignores deposition. Clusters have no country/region tag yet.
- Ensemble: 2 cycles only (3 once more cycles are stored).

### Test pass after Stage 2 (2026-11-14)

**Checked**
- 35 automated tests pass (`uv run pytest`, about 35 s). The 11 database tests run on a throwaway database that is created and dropped each time; real data is never touched.
- Covered: schema applied twice; upgrade of an older table; FIRMS and OpenAQ ingest idempotent, duplicates and dead sensors dropped, lon/lat order; an error page is a failure, not "no fires"; one failing source does not stop the rest and never prints a key; status STALE/EMPTY flags and exit code; a full simulation run in both UTC and India time zones, incl. point-in-time (fires and forecast cycles published after the run start are ignored).
- Forward and backward runs agree within 15% for a steady source (reciprocity). Same seed gives identical output.
- On the real data: random noise 3–8% per city at 100,000 particles; 400,000 particles change results by under 4%; halving the time step changes them by up to 11%. 25,000 particles is too few (up to 32% off).
- Real inputs are physically sensible: Delhi boundary layer about 100 m at night and 2,100 m mid-afternoon; winds up to 16 m/s; no negative or over-range station values.

**Fixed during the pass**
- Times read from Postgres were assumed to be UTC; a non-UTC session would have shifted fires by hours.
- Low end of the range ignored a member with zero smoke; hours a member does not cover are no longer counted as zero either (new table `sim_receptor_hourly`).
- `sim.run` split into a testable `run()`.

**Still weak**
- The top-10 cluster ranking per city is only partly stable between random seeds (6–8 of 10 shared). Rank small contributors with care, or use more particles (400,000 takes about 2.5 min per member).
- 161 fire pairs are the same fire seen by both satellites within 90 minutes; each counts as its own hour of burning.
- Stations median 141 µg/m³ and CAMS 62–77, against simulated fire smoke of about 0.1: the emission scale problem above, confirmed.
- Not tested: the data.gov.in fetcher against the real site; GFS download failure half-way; behaviour with zero fires in season; anything on a second machine.

### Improvement round (2026-11-14, branch `stage-2c-boundaries-emissions`)

**Added**
- **Boundaries:** Natural Earth (public domain) countries, states/provinces and disputed areas in table `boundary`; SQL function `place_of(point)`. A point in a disputed area is tagged `disputed` with the area's name, on every side, never as either country. Each fire cluster now has `country` and `region`; view `sim_source_share` gives the daily share per city by source (UTC days, forecast hours only).
- **Emissions, two cited methods side by side:** A) burned area, 0.14 km² per detected pixel × 902 g/m² crop fuel (FINN v2.5) — central and high; B) fire power × 1 h (Wooster 2005) — low. First run: 562 t PM2.5 (range 28–1,056 t). The range is honest: a factor of about 40.
- **No double counting:** the same fire seen by NOAA-20 and NOAA-21 in one pass window is one event, sized by the satellite that saw more pixels (659 detections → 555 events).
- **City numbers from backward runs:** air is followed back from each city and meets the fires on the way. Top-10 cluster ranking is now 6–10 of 10 stable between seeds (was 3–9), noise 2–6%.
- **Self-check in every run:** forward and backward doses are compared per city; outside 0.67–1.5 the city is printed and stored as low confidence. Now: Delhi 0.98, Lahore 1.10, Amritsar 0.87, **Chandigarh 0.48 (low confidence)**.
- **Divergence correction** for backward runs (found by the self-check: without it the two methods differed by up to 2× in real winds).
- **True level heights:** GFS geopotential height and terrain are ingested; 925 hPa is 570 m above the Punjab plain, not the 762 m assumed before.
- **Wider weather area** (domain + 4°, was 1°): particles lost from the grid fall from 65% to 42%. No extra download.
- **Zero-fire day** gives a zero run, not an error. Outlook peaks are reported for forecast hours only.
- **Status** now watches India *reference* stations separately, so a stale CPCB mirror cannot hide behind fresh low-cost sensors.
- 42 tests (was 35), incl. disputed class, two-satellite merge, terrain heights, spreading wind, daily shares.

**Station alternatives to data.gov.in (checked, none added)**
- data.gov.in and CPCB's own sites: still down / unreachable from this network.
- WAQI (aqicn.org): terms forbid redistributing cached or archived data, ask for notice before public use, and the feed is an index, not concentrations. Not usable for validation or a stored history.
- XKDR database: an archive (last export 2026-09-30), not live. Still right for Stage 3.
- OpenAQ stays the live source (148 India reference stations reporting).

**Still weak**
- Absolute smoke is still low: peaks of 1–2 µg/m³ at the cities against station medians near 140 (all sources). Only the last 24 h of fires are released and no fitted scale is used. Stage 3 decides.
- Chandigarh, next to the mountains: forward and backward disagree by 2×.
- Shares rest on fires seen in the last 24 h only; they are simulated and unvalidated, in both directions.
- Burn fraction for method A is assumed to be 100% (not read from the FINN paper). The 1-hour burn (method B) and horizontal mixing remain assumptions.
- Not built (needs your decision, touches the "no synthetic data" rule): repeating today's fires on forecast days 2–3.

### Hardening round before merge (2026-11-14, branch `stage-2d-history-hardening`)

**Added**
- **Three days of fires with real past winds.** Ingest keeps the first hours of every GFS cycle of the last 72 h (11 small files, about 1 GB download once, then one per new cycle) and 4 days of FIRMS. The run follows fires of the last 72 h and reports from 24 h before the run to 72 h ahead. Today: 2,277 detections → 1,733 events → 679 clusters, about 2,000 t PM2.5 (range 106–3,733 t).
- **Venting rule.** Where wind piles air up, the surplus (with its smoke) leaves through the top of the boundary layer; where wind spreads, clean air dilutes. This removed a false 9.8 µg/m³ spike at Chandigarh and makes forward and backward runs consistent.
- Pressure levels under the terrain use the surface wind (no made-up mountain flow).
- **Measured vs simulated line** in every run (measured = all pollution sources; low-cost sensors labelled).
- GFS files are written atomically; one missing old cycle no longer fails the ingest.
- pre-commit hooks installed on this machine (they had never run here; they caught one style issue).

**Tested**
- 46 automated tests pass, here and in a clean clone with a fresh environment (stand-in for a second machine).
- New tests: failed weather download leaves no half-written cycle and does not stop other sources; data.gov.in fetcher with paging (against a stand-in server, still never against the real site); past-wind cycles are used but never count as forecast members; piling-up wind; zero-fire day.
- Real ingest into a brand-new empty database works; the simulation then says clearly that weather is missing.
- On real data: country shares differ by at most 1 point between random seeds; city totals vary 0–7%; halving the time step changes totals by 0–10%; 7–9 of the top-10 clusters are stable.
- Forward/backward self-check: Delhi 0.92, Lahore 1.13, Amritsar 1.00, Chandigarh 0.62 (still flagged low confidence; its India share is 19% backward vs 29% forward).

**Still weak**
- **Simulated fire smoke is 0–3% of measured PM2.5** at the four cities right now (e.g. Delhi 0.1 of 201 µg/m³). Measured values include all sources, so this is not a skill score, but published stubble shares for mid-November are usually far higher. Treat absolute values as too low until Stage 3; shares and rankings are the usable output.
- Runtime is now about 3.5 min (was 2 min) because of the 3-day history; budget is 10 min.
- 95% of the smoke has left the weather grid, deposited or vented after 72 h; smoke that would return from outside is lost.
- GFS files are never pruned (about 80 MB per day).
- Still assumptions, not cited: 100% burn of fuel in a detected pixel, 1-hour burn (low method), horizontal mixing rate.
- Not built, awaiting your decision: repeating today's fires on forecast days 2–3.

### Fires on forecast days: research, backtest, what-if (2026-11-14)

**Research**
- US systems (HRRR-Smoke, NOAA air-quality forecast) repeat the latest day's fires.
- India's DSS (IITM) uses seen fires on day 1 and the long-term average for that calendar day on days 2–5. That needs a multi-year archive, which we will have in Stage 3.
- NASA Earth Observatory (Dec 2025): most stubble fires are now lit at 4–6 pm local time, after the early-afternoon satellite pass, so VIIRS misses many. This is the most likely reason our absolute smoke is far too low.

**Backtest on this season's real fires** (25 Sep – 13 Nov 2026, 38,000 detections backfilled; `uv run python -m sim.fire_forecast`)
- Exact place is not predictable: at 25 km cells every method is only 3–12% better than "no future fires".
- At 100 km blocks, a 2–3 day mean cuts the error by 27–37%.
- Totals are predictable: the 3-day mean misses the domain total by 23% (1 day ahead) to 32% (3 days), with similar skill for India (28–35%) and Pakistan (29–36%).
- Repeating only the last day is worse (35% on totals); adding a trend is worse still (44%).
- **Chosen: mean of the last 3 days**, repeated at the same place and time of day.

**Built**
- Every run now also gives a labelled what-if: observed fires plus assumed repeats. Stored separately everywhere (`pm25_whatif_ugm3`, `pm25_assumed_ugm3`, NetCDF `pm25_fire_whatif`); observed-only numbers are unchanged. Targeting and the ledger use observed fires only.
- Today: what-if peaks are 1–9× the observed-only peaks (e.g. Lahore 0.7 → 6.4 µg/m³).
- 48 tests pass. Runtime about 5 min with 3 forecast members (budget 10).

**Limits**
- The what-if is good for "how much smoke, roughly", not for "which fire". Backtest is one season, one satellite family, and backfilled data (fetched today, not point-in-time).
- Weather is not used (rain or a harvest ending will break it).


## Stage 2b — Live map (done, 2026-11-15)

**Works** (`uv run uvicorn api.main:app --port 8000`, then open http://localhost:8000)
- Installable web app (PWA) on a MapLibre globe with deck.gl: animated smoke particles (near ground vs aloft), smoke field, fires sized by power, animated wind at 4 levels, trapped-air shading, stations with freshness (reference vs low-cost, "no recent reading"), time slider from 24 h before the run to 72 h ahead with play.
- Click a city: outlook chart with low–high band and the what-if as a dashed line, measured PM2.5 now, CAMS value, model self-check, largest source clusters, and a "where its air comes from" overlay. Click a fire: emission range, which cities its smoke reaches, people reached.
- Targeting table (top 20 clusters by smoke × city population, next 48 h, with range across forecast runs) and cross-border ledger (daily shares per city, both directions in one view, ranges, disputed areas as their own class).
- Labels everywhere: "simulated – not yet validated", "Unofficial", the what-if label when that layer is on, a low-confidence warning for Chandigarh.
- The basemap is our own Natural Earth layer, so borders are drawn the same neutral way as in the tables; no third-party map tiles.
- API sends grids and particle tracks as small binary arrays: the whole first load is about 0.4 MB plus 1.2 MB of particle tracks (gzip). No large JSON.
- Permanent industrial hot spots (same spot on 10+ of the last 45 days: kilns, plants) are no longer treated as fires.
- 53 tests pass, incl. 4 API tests. Checked in a headless browser at desktop and phone sizes: loads with no errors, all layers and panels work, offline service worker registers.

**Thin**
- **Smoothness is not measured on real hardware.** The only browser available here renders in software (3 frames/s), which says nothing about a laptop or phone GPU. Please open it on your laptop and phone and tell me if it stutters.
- Libraries (MapLibre, deck.gl) and map fonts load from public CDNs with fixed versions; the first visit needs internet.
- No 7-day replay (SPEC §1): the slider covers 24 h back to 72 h ahead of the latest run only.
- "People reached" counts only the four tracked cities (a lower bound). No population grid.
- The top-ranked cluster today is a large fire area in the Rajasthan desert seen on 6 days; it may not be crop burning (no land-cover data), and crop emission factors are applied to it.
- Wind streaks are exaggerated for visibility and are not to scale.
- No login, no rate limits; meant for local use until Stage 9.

**Next (Stage 3)**
- Validation: hindcast 2024 and 2025 point-in-time, compare with stations, CAMS and DSS; fit and report the emission scale; show skill per city on the map.

## Stage 3 — Validation (done, 2026-11-15) — RESULT: SKILL IS WEAK

**Works** (`docs/validation.md`, README "Validation")
- 122 point-in-time hindcast runs: every day of 1 Oct – 30 Nov in 2024 and 2025 at 12:00 UTC, with the forecast cycle and fires published before then (database check + test). About 6 minutes per run.
- Station archive for the four city boxes by PySpark: OpenAQ archive (2025, Lahore) + XKDR (India 2024); 314,000 station-hours; readings at the instrument limit kept and flagged.
- Benchmarks: persistence, CAMS (same-day runs), the few published DSS values with sources.
- Skill per city and country in README; the map shows a badge per city, a past-seasons table in the city panel, and how far ledger shares moved in hindcasts.
- Labels changed from "not yet validated" to "skill per city shown"; a city is "useful" only if it passes in every season.
- 71 tests pass (18 new). Panels and labels checked in Windows Chrome on live data: no errors (the map canvas itself does not draw in that headless mode, so smoothness is still unchecked).

**Result**
- All 8 city-seasons: "not reliable here". Rise match -0.24 to 0.17, spike score 0.36 to 0.58 (0.5 = coin toss).
- Season-long pattern exists (0.42–0.75) but persistence is better and the simulation adds nothing reliable to it.
- Amounts low by roughly 6–20× against DSS season shares; the 2024→2025 drop in DSS is not reproduced.
- Ledger shares for the same day move 4–26 points (median) between day-ahead and same-day forecasts.

**Thin**
- Archive weather is 3-hourly (live: hourly); on live data that changed city means by 5–13%.
- One forecast member, one run per day, 500 particles per arrival hour.
- DSS comparison rests on 4 daily values and 2 season means from one news report of a CSE analysis.
- Lahore: one reference monitor in 2024, low-cost only in 2025. Amritsar: one station.
- The rise test uses total PM2.5; fireworks (Diwali), traffic and weather-driven build-up are in the measurements and not in the model. CAMS also scores low on it.
- No browser runs inside WSL here (missing system libraries); UI checks used Windows Chrome through a test-only harness.
- XKDR hour convention (start of hour) is assumed, not confirmed.

**Next (agreed 2026-11-15): improve the model, then re-score on the same two seasons**
- Missed late-afternoon fires; emissions per fire; smoke older than 3 days; a better test target than total PM2.5 change.
- Then Stage 3b (fire type) as added to STAGES.md.

## Model fixes after Stage 3 (code done 2026-11-15; re-scored 2026-11-18) — RESULT: STILL WEAK

**Re-score (2026-11-18)**
- 2024 and 2025 hindcasts re-run (point-in-time GFS 06Z), station archive re-downloaded (retries added for archive 500/503 errors), `sim.validate` run. Tables in `docs/validation.md`.
- 0 of 4 cities "useful" in either season, on either target. Region mean spike AUC 0.49–0.53.
- Simulation + persistence: −21% to +7% error change, no reliable gain.
- Emission scale fit: Delhi 7–16×, Chandigarh 18×, Amritsar 0.8–2.5×: too low in the east, about right near the border.
- Ledger share moves a lot day to day (Amritsar median 24–41 points).
- CAMS 2024–2025 loaded (`ingest.cams.archive`, called by hand: no command yet) and re-scored: CAMS change corr. 0.23–0.63, spike AUC ≥ 0.65 in 4 of 8 city-seasons. A total-pollution forecast catches rises; our fire-only one does not.
- Season emission check (rough: per-day max pixel count of any one satellite × FINN area and fuel × 2.5 for day fires): Indian Punjab + Haryana, Oct–Nov, 4.6 Tg dry matter (2024), 2.0 Tg (2025). Against ~10 Tg/yr (Liu et al. 2020, scope not re-checked), emissions are about 2–5× low: part of the 7–18× gap, not all.
- 5-day vs 7-day smoke on 3 days (2024-11-05, 2024-11-15, 2025-11-10): 7-day adds 0–16%, run time +35%. Keep 5 days.
- Third target, smoke tracers (rules in DECISIONS before results): Spark job now also loads CO and PM10 (`archive_tracer_hourly`), 1–55 reference stations per city. 0 of 16 useful. Fine fraction change corr. −0.12 to 0.30 (Amritsar 2025 range above zero, AUC 0.59). Weather-adjusted CO change corr. −0.34 to 0.19, below zero with the range below zero in 3 of 8: odd, not yet explained (possibly the ventilation step, or traffic CO dominating).

**Works** (all 74 tests pass, database tests included, 2026-11-16)
- Late-afternoon fires: day fires burn 12:00–18:30 IST (peak 16:30) and count ×2.5 for unseen fires. Same in the live run and the hindcast.
- Older smoke: followed for 5 days.
- New test target: fireworks days out, weather-driven build-up removed; old target still reported.
- Lucknow is a receptor; domain to 82°E.

**Thin**
- Four database tests were stale since the India-centric change (never run with a database): status count, a ledger fixture with no source abroad upwind, old grid width, 72 h fire window. Fixed in the tests; no model code changed. End-to-end tests now use a fixed night-time clock so they do not depend on the hour they run.
- Java 17 JRE unpacked in the user's home (no sudo); set JAVA_HOME before the Spark job.
- Timing and factor rest on one 2026 study of Indian Punjab and Haryana; hindsight for 2024–2025.
- Live run time with 5-day smoke measured 2026-11-28: 377 s model time, 6 min 26 s wall clock, 0.44 GB, 2 GFS members (the 18Z cycle failed to download), 955 clusters, 153,593 particles: within the 10-minute budget. The input fetch before it took 20 min (mostly GFS download); it is not part of the budget.
- Emission per detection unchanged; season total not yet checked against inventories.
- README now shows the re-score; earlier tables kept below it for comparison. The map reads the new skill from the database ("not reliable here" for all 4 cities).

**Next**
- Check the Liu et al. 2020 scope (area, months) before changing emissions; if it holds, a burn-completeness or area check on the FINN numbers.
- Wind uncertainty: winds are 1–2 m/s and the forecast north–south wind at Delhi is barely right, so one forecast run cannot give the plume path. A wind ensemble (NOAA GEFS, same AWS archive) would show that spread; check SPEC phase first, not built.
- Decide what the map claims while day-to-day timing has no skill (e.g. show season-level smoke and source shares, label daily changes "not reliable here" as now).

**Timing diagnostics (2026-11-18, exploratory, not targets; scratch scripts, not in the repo)**
- No time shift: scores at offsets of −2..+2 days are no better than at 0 in a consistent way.
- Not Monte Carlo noise: same run with another seed differs by 1–2%; simulated 24 h means are as persistent day to day as measured ones (lag-1 rank autocorrelation 0.63–0.90 vs 0.60–0.88).
- Not the change definition: what-if vs past-seen (used), seen vs past-seen, and run-to-run change all score alike. Their day-to-day sign flips are normal for differences of a persistent series.
- Biggest misses: Delhi 2024-11-17 (+255 µg/m³ measured, simulated +0.95), Delhi 2025-11-10 (+81 measured, simulated −17, lowest of the season).
- So the model is stable but puts smoke on different days than the stations see it. Left: weather input (wind), boundary-layer mixing, or fire smoke not driving day-to-day changes in these cities.

**Wind and CO checks (2026-11-26, exploratory)**
- CPCB station wind (OpenAQ, 2025 only; XKDR has none) cannot judge the GFS wind: speeds mostly < 1 m/s, and typical directions at Delhi stations range from 17° to 342° while GFS says about 305° (north-westerly, the usual Oct–Nov flow). A few stations agree with GFS to 20–35° (e.g. DTU, Vivek Vihar, Lodhi Road; Talkatora in Lucknow), but choosing them for agreeing is circular. Result: inconclusive, no sign of a gross GFS wind error.
- The weather input has wind at 10 m, 925, 850 and 700 hPa only: a coarse view of the shallow, stable air that carries smoke at night.
- Airport wind (METAR from the Iowa Environmental Mesonet archive, public domain, credit IEM; Delhi VIDP, Amritsar VIAR, Lucknow VILK; Chandigarh VICG has almost no reports), first 24 h of each run against the GFS 10 m wind used by the hindcasts. Speeds: GFS 1.2–1.9 m/s, airports 1.0–1.8. East–west part matches (rank corr. 0.52–0.91); north–south part does not at Delhi (0.03–0.06), weakly at Amritsar (0.28–0.45), well at Lucknow (0.74). Daily direction within 45°: Delhi 33–59%, Amritsar 41–61%, Lucknow 84%.
- Split by whether the forecast wind direction was right (both seasons pooled, fireworks days out): Delhi change corr. +0.35 (0.12 to 0.57) on 53 right-wind days vs −0.03 on 60 wrong-wind days (gap p = 0.07, permutation). Lucknow +0.24 vs −0.02 (12 wrong days only, p = 0.47). Amritsar the other way: −0.15 vs +0.46 (p = 0.01), not explained (it sits among the fires, so direction may matter less there). Suggestive for Delhi, not a consistent explanation; three cities tested, so treat one p-value of 0.07 with care.
- CO goes against simulated smoke even with no weather step (raw change corr. −0.31 to +0.19, 7 of 8 below zero), so the ventilation removal is not the cause. Not explained; one possibility is that north-westerly air that brings smoke also clears local traffic CO. City-station CO looks like a poor smoke tracer here.

**Lagged-cycle spread check (2026-11-28, rule fixed in DECISIONS before the result)**
- 122 runs re-simulated with the GFS cycle 24 h older (same fires; scratch script, not stored). Spread of simulated 24 h smoke between the two cycles, median 10–17%, 90th percentile 37–58%.
- (a) Spread does not mark wrong-wind days: AUC 0.51 Delhi, 0.45 Amritsar, 0.44 Lucknow.
- (b) Change corr. on low- vs high-spread days: Delhi +0.10 vs +0.28, Amritsar +0.14 vs 0.00, Lucknow +0.07 vs −0.02. Pooled gap +0.02, p = 0.45. **Fails the rule: no spread-based trust signal on the map.**
- The 2-member mean scores no better than member 0 (−0.12 to +0.17 either way).
- So cycle-to-cycle disagreement is small next to the miss. The error is shared by neighbouring GFS cycles (or is not wind at all), so a lagged ensemble cannot flag it.
- Live run timed: within budget (see Thin above).
- Then Stage 3b.

**Boundaries in India's official view (2026-11-28)**
- Countries from Natural Earth's India point-of-view file; J&K and Ladakh as on Government of India maps; nothing labelled "disputed" (map, ledger, API, report). Places checked: Muzaffarabad → Jammu and Kashmir, Gilgit, Aksai Chin, Siachen → Ladakh, Kalapani → Uttarakhand, Lahore → PK Punjab.
- Stored hindcast smoke once tagged "disputed" (1.4%) now counts as India; Pakistan shares unchanged.
- Thin: Natural Earth lines are 1:10m and approximate, not Survey of India data.

**Stage 3b, step 1 of 2: what burned (2026-11-28)**
- `ingest/landcover.py`: ESA WorldCover 2021 class shares per ~400 m cell (crop, tree/shrub/grass, built), 39 s to build, 7.9 MB. Checked: rural Barnala and Kaithal 98–99% crop, Rajaji and Corbett 100% tree/shrub/grass, Sambhar Lake and the Thar 0.
- `sim/firetype.py`: label + basis per cluster, stored in `sim_cluster` by every live run. Today's fires (28 Nov): 72% of fire pixels "likely crop-residue burning", 13% "forest / scrub", 15% "unknown".
- Emission factor per type done (crop 7.13, forest / scrub 12.6, unknown 9.87 g/kg; Andreae 2019). Season emission +3–5% in 2024–2025 (88–92% of fire pixels crop); hindcasts not re-run.
- Step 2 done: label and basis in the fire panel, map tooltip and targeting table (with a "crop fires only" filter, `?crop_only=true`); permanent hot spots shown as grey dots labelled "industrial (permanent hot spot)" (`/api/hotspots/{run}`); README credit and one line per audience per product.
- Hand-check, 30 clusters judged blind from Sentinel-2 imagery (my visual call, not ground truth): agree on 22 of 30 (73%). Crop label 9 of 10, unknown 7 of 10, forest / scrub 6 of 10. Misses: terraced or dry hill fields that WorldCover calls grass/shrub (labelled forest / scrub; 3 of 4 in Pakistan's hills), and town edges or bare fields near the 50% line.
- Fixed: the fire ingest now fills any missing day of the last 45 (NRT, stored as backfill), so the 10-of-45-days hot-spot rule works live: 46,598 older detections filled; 60 permanent hot spots on 28 Nov (26 in India, e.g. Gagal cement works HP, GAIL Pata near Auraiya UP, the Gotan / Ras cement belt in Rajasthan, Bawana, Bahadurgarh and Ghaziabad industrial areas). 33 of the 60 are in Pakistan's Punjab and Khyber Pakhtunkhwa (gas-field flares near Karak and Kohat likely; some Punjab spots may be repeated field burning, not checked).
- Thin: Grass and fallow terraces counted as "wild" push some hill farmland to forest / scrub. Bhuvan cross-check not done.
- Bhuvan LULC cross-check waits on a download request by the user (registered account needed).

**Six wind levels (2026-11-29 to 12-01, rule fixed in DECISIONS before the result) — RESULT: FAILS, back to three**
- GFS files now hold 975/950/925/900/850/700 hPa (replaced in place, no extra disk). Both seasons re-run with six levels.
- Weather-adjusted change corr. (day 1) rose in 2 of 8 city-seasons (rule needs 5), mean 0.04 → 0.03 (rule needs +0.05). Delhi improved a little (0.14→0.15, 0.21→0.24); Chandigarh 2024, Amritsar 2025 and Lucknow 2025 got worse. All verdicts still "not reliable here".
- The model reads only 925/850/700 (`MODEL_LEVELS`); seasons re-run with three levels so the database matches docs/validation.md.
- Reading: the 10 m to 925 hPa gap is not what limits skill; the forecast wind itself is (see the wind checks above).

## Stage 4 — GRAP orders and rules, scratch agent (2026-12-01) — DONE

**Works**
- `ingest/grap.py`: lists GRAP orders and schedules from caqm.nic.in's public site feed (lists + site search), downloads PDFs (polite), page text, local OCR for scanned pages (RapidOCR in a Python 3.13 env; 70 pages). 95 orders (5 Oct 2022 – 17 Nov 2026), 8 schedule versions (Aug 2022 – Sep 2026).
- `agent/llm.py` + `agent/grap_extract.py`: plain OpenAI-compatible client, provider from env only; every field must carry a quote found on its page (≥90% fuzzy), else review CSV. Tables `grap_order` (88 actions in 86 orders, 77 verified) and `grap_restriction` (407 actions, 346 verified) with source URL + page.
- Accuracy on 20 fresh random orders: date 20/20, stage + action 18/20, effective time 20/20, AQI 11/16. First 20 (used to fix the prompt): stage + action 16/20.
- Tests: `tests/test_grap.py` (dates from titles, OCR-tolerant quote check, page relocation, stage headings, address pages).

**Thin**
- AQI cited: 69%; stage thresholds ("AQI >450", "301-400") still read as values; values equal to a bound go to review.
- Effective time: orders almost never state a clock time ("with immediate effect"), so it is mostly empty; the order date is the reliable time.
- Schedules not hand-checked; missing stages in three versions (Jul 2023 IV, Oct 2023 III (OCR), Sep 2024 IV mostly). 40 restriction quotes not found (mostly the OCR'd Oct 2023 schedule).
- Orders with garbled text layers (e.g. 5556) can be missed; they land in review as "no action found".
- Pre-emptive / court-driven flag: only `basis` from the model; not hand-checked.

**Next**
- Stage 5 (GRAP Ahead) uses `grap_order` stage/action/date as the target; hand-check the schedule tables before showing any rule on the map.

## Stage 5 — GRAP Ahead (2026-12-01) — DONE
Works
- `uv run python -m model.grap_ahead` (one command): stage-in-force labels from the CAQM orders (4 hand fixes, `model/grap_label_fixes.csv`), backtest on 122 hindcast days x 3 leads, `docs/grap_ahead.md` track record, README block, today's outlook in `grap_outlook` / `grap_outlook_run`; `--refresh` fetches live inputs and new orders first.
- Backtest (Brier, pooled over stages and leads, out of sample): model 0.055, persistence 0.050, CAMS-AQI 0.324. Model − persistence +0.005 (90%: −0.017 to +0.034) -> by the pre-registered rule **persistence ships**, and the page says so.
- Model is better on Stages I–II (0.027/0.019 vs 0.050) and warned of 2 of 7 new invocations 1–3 days ahead (persistence: 0 by design); worse on Stages III–IV.
- Map: GRAP button in the header (`web/grap.js`, `/api/grap-ahead`): stage in force with CAQM PDF + page, chance per stage for 3 days, method, backtest skill, "unofficial", stale warning.
Thin
- Two seasons, 2–3 invocations per stage; Stage IV only in 2024. Backtest only Oct–Nov (hindcast days).
- CAMS reads about half the measured PM2.5 on Stage III/IV days, so the raw CAMS-AQI baseline almost never calls Stage III/IV.
- Persistence probabilities shown are in-sample backtest frequencies.
- Live outlook today used only the orders (persistence); live model inputs were stale (last ingest 28 Nov). `--refresh` not run in this session.
- Map card not checked in a browser yet.
Next
- More hindcast days (Dec–Jan) and a third season, then re-run the same pre-registered comparison.
- Stage 6 (LangGraph agent, claim checker, alerts).

## Stage 6b — In-city hot spots (2026-12-03) — DONE
**Works**
- `model/city_air.py` + `/api/city-air/{city}`: stations within 35 km (Delhi) / 20 km (others), latest PM2.5 within 6 h, worst-first; reference monitors and low-cost sensors listed apart; stale ones counted, not shown; India AQI band, guidance in English and Hindi, reading time and source on every row.
- Map: stations coloured by India AQI band (legend too); "Worst areas now" in the My city card; click a station row to fly to it. Nothing is painted between stations.
- Coverage per city (`uv run python -m model.city_air`); a station speaks for about 5 km:

Station coverage, 2026-12-02 23:55 UTC (fresh = reading within 6 h)

| City | Radius | Stations | Fresh ref. | Fresh low-cost | Median age | Area within 5 km | Thin |
|---|---|---|---|---|---|---|---|
| Delhi | 35 km | 78 | 59 | 17 | 1.7 h | 59% | 2 station(s) not reporting |
| Chandigarh | 20 km | 4 | 3 | 0 | 1.7 h | 14% | 14% of the city is within 5 km of a fresh station; 1 station(s) not reporting |
| Amritsar | 20 km | 1 | 1 | 0 | 1.9 h | 6% | only 1 fresh reference monitor; 6% of the city is within 5 km of a fresh station |
| Lucknow | 20 km | 6 | 6 | 0 | 1.7 h | 26% | 26% of the city is within 5 km of a fresh station |

**Thin**
- History is only as dense as the ingest runs: keep `uv run python -m ingest.run --only openaq --every 60` running for an hourly history (nothing runs it automatically before Stage 7).
- Chandigarh, Amritsar and Lucknow: most of the city is more than 5 km from a fresh station. Amritsar has one monitor.
- One-hour values are compared with 24-hour index ranges (stated on the card). data.gov.in is not used (often down; 24 h averages).
- Hindi text not checked by a native speaker; the headless test browser had no Devanagari font.

**Next:** Stage 6 (LangGraph agent, alerts), or Stage 7 (automatic refresh) when v3 starts.

## Stage 6 — LangGraph agent, alerts (started 2026-12-03) — IN PROGRESS
**Step 1 done: LangGraph order reader + comparison**
- `agent/graph.py` (LangGraph + ChatNVIDIA): read -> check (quotes on page, AQI not a stage bound, title vs actions) -> fix (≤2 rounds) -> human approval (interrupt) -> store. `uv run python -m agent.graph --new` reads new CAQM orders and asks before storing each.
- `agent/eval/comparison.md` (same 20 hand-checked orders, same prompt and model): stage + action 18/20 -> 19/20, AQI 11/16 -> 13/16, left for review 11 -> 3, LLM calls 20 -> 32.
- Thin: the checker rules were written after seeing scratch errors on these 20 (favours LangGraph). It now drops real readings of exactly 401 (a stage bound). Order 5556 (garbled text) still missed by both.

**Step 2 done: daily brief** (`uv run python -m agent.brief`, `/api/brief`, card on My city, EN/HI)
- LangGraph: facts (stations, GRAP stage and outlook, smoke trend with skill verdict, freshness) -> draft -> check -> fix (≤2) -> fixed template if still failing. Checker: every number must be in the facts; must name the GRAP stage, say "unofficial", "simulated", and which data is stale; no blame words.
- First real brief (3 Dec): passed on the LLM draft; earlier drafts were caught leaving out the stage and units.
- Thin: advice wording is not checked against the band guidance (only numbers are); Hindi not checked by a native speaker; brief is not scheduled (run by hand until Stage 7).

**Step 3 done: in-app questions by search only (no LLM)** (`agent/qa.py`, `POST /api/ask`, box in the GRAP card)
- Understands stage (I–IV / 1–4), who it is for (construction, vehicles, schools, industry, dust), "now", city + air. Answers: stage in force with order PDF; machine-read schedule rules (verified quotes, current schedule, stages up to the one asked) with PDF + page; full-text search of order and schedule pages; measured air in a city.
- Question sent by POST, not logged or stored. If no rule matches the stage asked, it says so in plain words ("does NOT mean it is allowed") and shows the schedule pages.
- Thin: keyword search, English only; the Sep 2026 schedule has no machine-read Stage III construction rules (extraction gap), so that answer leans on page search; schedule tables still not hand-checked.

**Step 4 done: claim checker** (`agent/claims.py`, `agent/claims.csv`, `/api/claims`, "Claims checked" in the Sources tab)
- Hand-curated claims (who, when, URL, exact words), rated by fixed rules (no LLM): share of ALL pollution -> can't tell (fire-smoke amounts not validated); share of FIRE smoke from a country -> hindcast ledger (one run per day, first 24 h) widened by the median forecast-to-forecast change.
- 5 drafts: 4 CPCB bulletins quoting IITM (14/19/24/26 Nov 2024, 33% -> 6% of Delhi PM2.5): can't tell. The Pioneer, early Nov 2025, Pakistan crop-fire smoke reaching Delhi-NCR: consistent (Pakistan 0–32% of simulated fire smoke, mean 9%, over 8 days).
- Nothing is published until `uv run python -m agent.claims --approve ID`; a changed rating drops the approval.
- Thin: claim wording for the CPCB bulletins comes from search snippets (PDF download was not possible here): check each PDF before approving. Pioneer date is approximate. "Adds to" read as ≥10% of fire smoke (our threshold). Hindcasts are country-level only, so claims about an Indian state can't be rated yet.

**Step 5 code done: in-app profile + web push alerts, EN/HI** (`agent/alerts.py`, `/api/push/*`, `/api/grap-rules`, "Alerts" + "For you" in the GRAP card)
- Profile = user type + language only, kept with the browser's push subscription; "Turn off" deletes both from the server. No name, email, phone or location; logs hold counts only (`alert_log`).
- Trigger: the stage in force changes (approved CAQM orders). Each browser is told once per change; dead subscriptions (404/410) are deleted. Turning alerts on sends the stage in force at once.
- Every alert (fixed wording, no LLM): stage + order PDF page, top schedule rule for that user type + page (or "no rule found; that does NOT mean it is allowed"), outlook probability + 1-day accuracy (87% of 122 days), outlook date and "out of date" if >2 days old, "unofficial". Tapping opens the GRAP card with the full cited rule list.
- Works: 5 tests (`tests/test_alerts.py`); card checked at phone width; endpoints reject bad subscriptions.
- Thin: GRAP Ahead ships "stage stays", so alerts never warn before CAQM orders (they say so). Hindi alerts give the rule count and page, not the rule text (no checked translation). The live outlook is from 2 Dec and new orders since 17 Nov have not been read: run `model.grap_ahead --refresh` and `agent.graph --new` before relying on it. Headless Chromium refuses push, so the real-phone test is still to do. `agent.alerts` is run by hand until Stage 7.

**Still to do:** a real phone receives a push alert (needs an HTTPS address for the app and a real VAPID_SUBJECT contact).

## Later
- OAQ (oaq.notf.in) low-cost networks Airnet (CSTEP) and Aurassure for more Indian sensors: no open API (session-gated) and CC BY-NC-SA 4.0; asked for API access, add only after written OK. Not on OpenAQ (Aurassure there is Africa only, checked 2026-12-24).
- GRAP Ahead: bias-correct CAMS against stations before the AQI threshold (a new baseline, register before testing).
- Land-cover mask so non-crop fires (desert, forest) are labelled and get their own emission factors.
- Gridded population for a real "people reached".
- Geostationary fire data (Meteosat over the Indian Ocean, GEO-KOMPSAT-2A) to catch the 4–6 pm fires that polar satellites miss; check access and terms first.
- Calendar-day fire climatology for days 2–5 (the DSS method) once the 2024–2025 archive is loaded in Stage 3.
- Ingest GFS geopotential height and terrain so wind levels sit at true height above ground.
- Ingest GFS rain rate for wet deposition.
- Persistence emissions (repeat today's fires on forecast days 2–3), clearly labelled.
- ISRO INSAT-3D/3DR/3DS aerosol optical depth (MOSDAC, 30 min, both countries) as an independent check on where the simulated plume is. Column haze, not ground PM2.5, so not a station substitute. Checked 2026-11-14: free with registration; general accounts may get data 3 days late (live needs a privileged account or standing order); redistribution/display terms not stated on the pages read (read `mosdac-data-guidelines` PDF first). NavIC is navigation only: no air-quality data.
- Pakistan reference data: ask Punjab EPA for permission or a feed; US Embassy Lahore/Islamabad monitors show no data on OpenAQ after March 2025.
- Bias-correct Lahore low-cost sensors against the embassy history (Stage 3 topic).
- CPCB-direct fetcher once `airquality.cpcb.gov.in` is reachable and its terms are read.
- Fire type is now Stage 3b. Alerts to authorities (asked 2026-11-15). Possible: label each fire "likely crop-residue burning" from land cover (cropland), harvest calendar, size and time of day, and send the ranked list to district officials (this is the v2 targeting brief, SPEC §2). Not possible from satellites: who lit a fire or why, so no "deliberate" label and no blame wording. Needs first: a land-cover mask, better arrival skill than Stage 3 found, and a named, consenting recipient for any automatic message.
- (ideas only; not built)
- Dust (Thar, Pakistan, Middle East) is likely the main cross-border input for Mumbai and the west in the pre-monsoon; the model is fire smoke only, so it is not covered.
- Smoke leaving India (to Lahore, Dhaka, Kathmandu) could come back as a separate two-way view.
