# Decisions

One line each: what — why — alternative.

## Stage 0
- Python >=3.12 with uv, `package = false` — flat top-level folders, no build step needed — alternative: installable `src/` package.
- `airflow/`, `dbt/`, `web/`, `k8s/` have no `__init__.py` — a Python package named `airflow` would shadow the real Airflow library — alternative: rename folders.
- Postgres image `postgis/postgis:16-3.4` — official PostGIS build, stable — alternative: Postgres 17 or TimescaleDB.
- Kafka and Airflow are Compose profiles, off by default — 16 GB RAM laptop; they are v3 work — alternative: always on.
- Kafka `apache/kafka:3.9.1` single-node KRaft, 1 GB cap — no ZooKeeper, least memory — alternative: Redpanda.
- Airflow `apache/airflow:3.0.6` in `standalone` mode, metadata in a separate `airflow` database on the same Postgres, 3 GB cap — one container, fine for dev — alternative: full multi-container Airflow.
- Test for PostGIS skips (not fails) when the DB is down — tests stay runnable without Docker — alternative: hard fail.
- pre-commit: ruff, ruff-format, large-file (1 MB) and private-key checks — stops data files and keys getting committed — alternative: CI only (CI is Stage 9).
- Data files (`data/`, GRIB, NetCDF, Zarr, Parquet) are git-ignored — size and source terms — alternative: Git LFS.
- LLM settings come only from `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY` — provider swap without code changes (SPEC §8) — alternative: provider-specific config.
- Postgres password only from `.env` (compose fails fast if unset, no default anywhere) — no credential in git, GitGuardian clean — alternative: Docker secrets (overkill for local dev).

## Stage 1
- GFS grid stored as one cropped NetCDF per cycle in `data/gfs/`, catalogue row in Postgres — grids are arrays, not rows; about 2 MB per cycle — alternative: PostGIS raster or one row per grid cell.
- GFS 0–72 h hourly, domain + 1° pad, raw GRIB deleted after cropping — smoother particle motion; about 700 MB download and 2.5 min per cycle, 6 MB kept — alternative: 3-hourly (`--gfs-step 3`, a third of the download).
- "Latest cycle" = newest init whose f072 file exists on AWS — never a half-uploaded run — alternative: take the newest folder.
- `published_at` = source publish time when given (GFS: S3 Last-Modified), else time first fetched (`published_basis = 'first_seen'`), never updated — honest point-in-time bound — alternative: assume publish = observation time (leaks future data).
- Schema applied from `ingest/schema.sql` on each run (idempotent) — works on an existing DB volume — alternative: Docker init script (runs only on a fresh volume) or dbt (later).
- Live stations come from OpenAQ v3 (`/locations` by bbox + `/parameters/2/latest`, about 25 calls) — CPCB-direct is unreachable here and OpenAQ's CPCB mirror is fresh again — alternative: CPCB portal API (base64-wrapped, terms unchecked).
- "Latest" values older than 7 days are not stored — dead sensors are not current data — alternative: store all and filter later.
- data.gov.in is optional: without `DATAGOV_API_KEY` it reports "skipped" — site is down, key not available — alternative: fail the whole run.
- data.gov.in values stored as `pm25_avg_as_published`, unit "as published" — the feed's unit could not be checked — alternative: assume µg/m³.
- Punjab EPA (aqi.punjab.gov.pk) not used — HTTP 403 to scripts and no terms readable — alternative: scrape it (not without permission).
- HTTP errors log host and status only — FIRMS and data.gov.in put the key in the URL — alternative: log full URLs.
- Status exits 1 when a required source is STALE or EMPTY; limits: GFS 14 h, FIRMS 24 h, stations 6 h, CAMS fetch 24 h — usable by a scheduler later — alternative: print only.

- Readings keyed by OpenAQ sensor id — a station can carry more than one PM2.5 sensor — alternative: one reading per station and hour.
- `--every MIN` loop in `ingest.run` for hourly runs — builds station history now without v3 tooling — alternative: cron or Airflow (v3).
- ISRO INSAT AOD not built, listed under Later — outside SPEC; column AOD is not ground PM2.5 and MOSDAC terms are unclear — alternative: add as a validation layer after the terms are read.

## Stage 2
- Pure NumPy particle model, 10-minute steps, bilinear/linear interpolation — 100k particles × 2 members in 73 s on the laptop — alternative: numba or a compiled model (HYSPLIT/FLEXPART; heavier, licence terms).
- Boundary layer: particles inside it are re-mixed over its full depth every step; particles above stay aloft until it grows back — simple, testable well-mixed assumption with a night residual layer — alternative: turbulent velocity scheme.
- Ground concentration = in-layer mass / (cell area × local boundary-layer height) — far less noisy than counting particles in a thin surface slab — alternative: fixed 0–100 m layer.
- Emissions: FRP × 1 h × 0.368 kg/MJ (Wooster 2005) × EF 6.26–8.0 g/kg (Akagi 2011, Andreae 2019) — cited, transparent, no tuning — alternative: scale to match observations now (not before Stage 3 validation).
- No hand-tuned scale factor although values are about 100× too low — a fitted factor belongs to validation, with held-out data — alternative: borrow a factor from the literature.
- Clusters by PostGIS `ST_ClusterDBSCAN` (0.05°, min 1 point) — one SQL line, no extra library — alternative: grid cells or scikit-learn.
- Receptor value = mean over a ±0.25° box — city-scale average, stable with 100k particles — alternative: single grid cell.
- Hours before the newest cycle starts use the previous stored cycle (else the first forecast hour) — fires seen before the cycle still get real winds, point-in-time safe — alternative: start all smoke at cycle start.
- Ensemble members = previous cycles (≤ 12 h older) with the same fires; range = min/max member × low/high emission factor — SPEC §4 — alternative: perturbed winds.
- Gridded output in `data/sim/*.nc`, tables for run, clusters and contributions in Postgres — grids are arrays; tables are queried by the map — alternative: all in Postgres.
- `ingest.run` keeps the previous GFS cycle too (`--gfs-back 1`) — needed for the ensemble and pre-cycle winds; +700 MB download once per cycle — alternative: single cycle, no forecast uncertainty.
- Country/region tagging of clusters left to Stage 2b — boundary choice is sensitive and needs the owner's decision — alternative: pick a boundary file now.

- Database tests use a throwaway database per test (`tests/conftest.py`) and skip when Postgres is down — real tables are never touched — alternative: transactions on the real database.
- Test weather and fires are made-up arrays, used only inside tests — exact answers are known, so physics can be checked — alternative: recorded real files (large, answers unknown).
- Particle count stays at 100,000 — noise 3–8%, 78 s; 400,000 gains under 4% for 4× the time — alternative: 400,000 (still inside the budget).

## Improvement round (after Stage 2)
- (Replaced 2026-11-28, see below.) Boundaries: Natural Earth 1:10m countries, admin-1 and disputed areas; disputed areas are their own class and win over any country — neutral, same rule on every side; public domain — alternative: one country's official map, or OSM (ODbL).
- Ledger days are UTC days — India and Pakistan clocks differ by 30 min; neither is favoured — alternative: local day per city.
- Central emission = burned-area method (FINN v2.5: 0.14 km²/pixel, 902 g/m²), low = fire-power method; both stored per row — two published methods bracket the truth better than one; no fitting to our own observations — alternative: one method with a tuned factor.
- High emission factor 13.4 g/kg (FINN v2.5 crops), low 6.26 (Akagi 2011), central 7.13 — spans the published range — alternative: Andreae (2019) only.
- Fire event = touching pixels in one 6-hour pass window, sized by the satellite with more pixels — removes NOAA-20/21 double sightings without merging separate fires — alternative: count every detection.
- City contributions come from backward runs (500 particles per city-hour), the map field from the forward run — every backward particle counts for its city, so ranking noise drops — alternative: forward only with 4× particles.
- Backward weights are multiplied by exp(−divergence × time) — needed for forward/backward agreement in real winds (no vertical wind in the model) — alternative: ingest vertical velocity and advect in 3-D.
- Forward/backward ratio outside 0.67–1.5 marks a city low confidence — a built-in, per-run quality flag — alternative: no flag.
- Wind levels use GFS geopotential height minus terrain; levels under the terrain sit just above ground — alternative: standard-atmosphere heights.
- Weather area = domain + 4° — byte-range downloads fetch the whole globe anyway, so this costs only 13 MB per cycle — alternative: + 1°.
- WAQI not used — its terms forbid archived redistribution and it gives an index only — alternative: use it for display only (still needs notice).
- Repeating today's fires on days 2–3 not built — it invents future inputs; owner's call under the "no synthetic data" rule — alternative: build it as a labelled what-if.

## Hardening round before merge
- Past winds = first 6 hours of each older GFS cycle (72 h back) — every past hour uses the newest forecast issued by then: real, point-in-time safe, and small — alternative: reanalysis (not allowed in backtests) or no history.
- Fires of the last 72 h are simulated, results reported from 24 h before the run — smoke lives for days; yesterday's fires matter today — alternative: last 24 h only (under-supplies today).
- Backward air older than 96 h is dropped — it has lost its smoke; keeps runtime inside budget — alternative: follow all air to the first fire.
- Venting rule: convergence removes mass (forward), divergence dilutes (backward weight ≤ 1) — the model has no vertical wind; this keeps both directions consistent and removes heavy-tailed weights — alternative: ingest vertical velocity for 3-D transport.
- Under-terrain pressure levels take the 10 m wind — GFS fills those levels with extrapolated values — alternative: mask mountain cells.
- "Measured vs simulated" is shown as context only, never as skill — measured PM2.5 includes all sources; skill needs Stage 3 — alternative: hide it.
- Merged to main by pull request after the clean-clone test — one reviewed history; earlier stage branches are contained in it — alternative: merge each stage branch separately.

## Fires on forecast days
- Future fires = mean of the last 3 days, same place and time of day — best on totals in the season backtest (23–32% error) and tied best at 100 km; matches the 72 h fire window — alternative: repeat the last day (35% error), 7-day mean (biased low while the season grows), day-of-year climatology (needs the archive).
- The what-if is stored and shown separately from observed-fire results, with its own label — it is an assumption, not data ("no synthetic data" rule) — alternative: fold it into the main forecast.
- Targeting and the cross-border ledger use observed fires only — the backtest shows place is not predictable — alternative: include assumed fires.
- Method is chosen on 1° block error, not 25 km cells — smoke travels 100+ km, and no method has skill at 25 km — alternative: cell error (would favour over-smoothed 7-day means).
- Season backfill rows are marked `published_basis = 'backfill'` with today's fetch time — they can never pass as data that was available earlier — alternative: pretend they were live.
- Forward particle cap raised to 150,000 — observed and assumed fires share it — alternative: keep 100,000 (noisier map).

## Stage 2b
- Web app is plain HTML/CSS/JS modules with no build step — no Node on the machine, nothing to compile, easy to read — alternative: React/Vite build.
- MapLibre GL JS 5.24.1 and deck.gl 9.4.1 from unpkg at fixed versions, cached by the service worker — each file is over the 1 MB commit limit — alternative: vendor them in the repo.
- Basemap = our own Natural Earth boundaries served by the API — one neutral depiction of borders everywhere, works offline — alternative: third-party tiles (their border choices, extra terms).
- Grids drawn on canvases as MapLibre canvas sources; points and lines in deck.gl (overlaid, not interleaved) — both work on the globe — alternative: deck.gl BitmapLayer.
- Binary formats: uint8 log-scaled fields, uint16 particle positions, int8 winds — about 1.6 MB for everything on first load — alternative: JSON (10× larger).
- Targeting weight = city population from Natural Earth populated places — public domain, already in our source — alternative: gridded population (new dataset).
- Fire markers, India, Pakistan, disputed and what-if colours come from a colour-blind-checked palette; countries always carry a text label — never colour alone — alternative: red/green.
- Static hot spots (10+ days of the last 45 at one ~1 km spot) are dropped before simulation — crop fires do not burn one spot for weeks — alternative: FIRMS "type" flag (archive product only).
- Headless-browser libraries were unpacked into the scratch folder, not installed system-wide — no sudo, nothing changed on the machine — alternative: `playwright install-deps`.

## Stage 3
- One hindcast run per day at 12:00 UTC with the 06Z forecast cycle — why: it is the first run that has the afternoon satellite pass (most fires) and a complete cycle (published about 09:50 UTC); alternative: every cycle (4× the cost for little extra).
- Hindcasts in their own tables (`hindcast_*`), not `sim_*` — why: a past-season run can never show up on the live map; alternative: a flag on `sim_run`.
- Point-in-time enforced by a database CHECK on `hindcast_run` plus a pytest — why: dbt is not set up yet; alternative: wait for the dbt test (Stage 7/9).
- Archive fires = FIRMS standard product with an assumed 3-hour publish delay — why: the live feed of 2024/2025 is no longer served and the archive has no publish time; alternative: none found.
- Archive weather every 3 hours, not every hour — why: 40 GB download instead of 120 GB; a test on live data gave 5–13% more smoke at two cities and a near-identical day-to-day pattern; alternative: hourly.
- Hindcast uses the newest forecast cycle only and no forward (map) run — why: receptor numbers come from the backward run; keeps a run at about 7 minutes; alternative: full live configuration (3× the time).
- Stations: OpenAQ archive for 2025 and for Lahore, XKDR for India in 2024 — why: XKDR's CPCB data ends 2025-09-01 (the spec expected it to cover 2025), and OpenAQ's archive has no CPCB stations here in 2024; alternative: one source only (would lose a season).
- City value = median of reference monitors each hour; low-cost sensors only when no reference monitor reports — why: same rule in both countries; alternative: mean (sensitive to one bad sensor).
- Values at the instrument limit are kept and flagged, not dropped — why: SPEC §3 (censored, not missing); a median is not moved by them.
- Skill is judged on arrival (rises and spikes), not on amounts — why: the model has fire smoke only and stations measure everything; alternative: error in µg/m³ (would mostly measure the missing sources).
- "Useful" rule fixed before seeing results: spike AUC ≥ 0.65 and change correlation's 90% range above zero, in every season with data — why: avoids tuning the bar to the result; alternative: judge by eye.
- Ranges from a 5-day block bootstrap — why: consecutive days are not independent; alternative: ordinary bootstrap (ranges too narrow).
- No fitted emission scale is applied to the live map — why: a straight-line fit also absorbs non-fire pollution on calm days, so it is an upper guide only; it is reported, not used.
- CAMS benchmark = Open-Meteo history (same-day CAMS runs) — why: older CAMS forecast runs are not served there; this favours CAMS and is stated; alternative: Copernicus ADS download (new account, larger job).
- DSS benchmark = only values quoted with a date in a published source (`docs/ref/dss_delhi_stubble_share.csv`) — why: no download API (SPEC §3); alternative: none without access.
- Ledger range = how far a share moved between the day-ahead and same-day hindcast — why: measures real forecast uncertainty, independent of the emission scale; alternative: member spread only (already shown).
- Fire query: the hot-spot list is computed once per query (`MATERIALIZED`) — why: with a full season loaded the old form took over 10 minutes; results are identical.
- Java 17 runtime in the user folder for Spark — why: no admin rights needed; alternative: system package.

### Terms / licence per source (as understood on 2026-11-14; re-check before any public launch)
- NOAA GFS on AWS Open Data — US Government open data, no use restrictions; credit NOAA/NCEP.
- NASA FIRMS — free and open (NASA data policy); MAP_KEY limit 5,000 transactions per 10 min; cite NASA FIRMS / LANCE; NRT data is not for life-safety decisions.
- OpenAQ v3 — free API key, 60 requests/min; licence belongs to each original provider, so credit OpenAQ plus the provider (CPCB, AirGradient: CC BY-SA 4.0, Hawanama, AirNow). Per-location licence field was empty for CPCB: to verify.
- data.gov.in — Government Open Data License – India (attribution required); free key. Not yet used.
- Open-Meteo air-quality API (CAMS) — data CC BY 4.0, free tier is non-commercial and under about 10,000 calls/day; credit Open-Meteo and "Copernicus Atmosphere Monitoring Service".
- Punjab EPA — terms not found; not used.
- Natural Earth — public domain; no restriction, credit optional ("Made with Natural Earth").
- WAQI / aqicn.org — not used: no redistribution of cached or archived data, attribution and prior notice required.
- MapLibre GL JS (BSD-3-Clause) and deck.gl (MIT), loaded from unpkg; map fonts from demotiles.maplibre.org (Noto Sans, OFL).
- FINN v2.5 — only published method constants are used (Wiedinmyer et al. 2023, CC BY 4.0), not its data.
- OpenAQ archive on AWS (`openaq-data-archive`) — public, no key; data keeps each provider's licence (CPCB, AirNow / US State Department, AirGradient and other sensor networks); credit OpenAQ and the provider.
- XKDR Forum India Air Quality Database — CC BY 4.0; credit "India Air Quality Database, XKDR Forum" plus CPCB and AirNow; used for validation only.
- NASA FIRMS standard (archive) product — same terms as the near-real-time feed; credit NASA FIRMS.
- Scope is India-centric (15 Nov 2026): receptors are Indian cities only; ledger shows inflow split by Indian state and neighbouring country; fires abroad still simulated — owner wants the product to answer "what reaches Indian cities and from where" — alternative: two-way ledger with Lahore/Dhaka/Kathmandu as receptors (dropped).
- No station ingest outside India — no receptors abroad, and Punjab EPA terms were unclear — alternative: Pakistan stations for validation; cost: foreign source shares can't be checked at the source, and the ledger says so.
- Regions phased North (v1) → East, West, South (v3); v1 domain widened to 82°E to include Lucknow — keeps the 10-minute laptop run and disk budget — alternative: all India from v1 (about 6x the area).
- West/South get the stagnation outlook first; ledger shown there only with validated skill — fire smoke is expected to be a small share of their pollution, to be measured in the hindcast, not assumed — alternative: leave those cities out.
- Ledger rows carry `source` (country class) plus `state` (Indian state, else empty); map bars keep one colour per country class with Indian states as separate labelled segments in A–Z order — same method for states and countries, order never by rank — alternative: one colour per state (not readable, not colour-blind safe).
- Old Lahore rows (simulation, hindcast, station archive) stay in existing databases and are filtered out by the receptor list — no destructive migration — alternative: delete them.
- Validation "region" replaces "country" as the grouping (scope `region` in `validation_skill`); all v1 receptors are North — alternative: keep a one-country table.
- Lahore removed from published result tables by hand, other numbers untouched, with a dated note in `docs/validation.md` — no database here to regenerate the report — alternative: leave stale tables until the next re-score.
- Lucknow added as a receptor and the domain edge moved to 82°E in code (15 Nov 2026) — the earlier decision was only on paper — alternative: wait for v3.
- Day fires are spread over the afternoon (12:00–18:30 IST, peak 16:30) instead of one hour from the sighting — geostationary images show the burning peaks at 16:00–17:00 IST in 2024–2025 (Jethva 2026, doi:10.3390/rs18101506); a later peak cut the Delhi bias in another model (Biswal et al. 2025, doi:10.1039/d5ea00052a) — alternative: geostationary fire data itself (still under Later: needs a terms check).
- Day fires are multiplied by 2.5 for the fires the 13:30 pass misses (56% missed in 2024, 64% in 2025, mean 60%; Jethva 2026) — one factor for all years and all places, so ledger shares do not move and no year gets its own hindsight number — alternative: a factor per year (leaks later knowledge into each season) or only for Indian Punjab/Haryana (different method per source area).
- That timing and factor are hindsight for the 2024–2025 hindcasts (published 2026) — said in the report; inputs stay point-in-time — alternative: validate on a 2026 season only (not over yet).
- Emission per detection (FINN area and fuel) left as it was — after the 2.5 factor the season total should be near published inventories (Liu et al. 2020: about 10 Tg dry matter a year across north India); to be checked on the fetched fires before the re-run — alternative: fit a scale to stations (mixes in non-fire pollution).
- Smoke followed for 5 days (fires and air age 120 h, was 72 h and 96 h); the what-if repeat for coming days still uses the last 3 days — still spells last about that long — alternative: 7 days (to be compared on sample days; about 1.5x the run time).
- Second test target, fixed before any new result: Diwali fireworks days left out, and the change in forecast ventilation removed from both measured and simulated change (partial rank correlation); same thresholds; both targets always shown, verdict uses the adjusted one — total PM2.5 change also holds fireworks and still-air build-up — alternative: a smoke tracer (CO, PM2.5/PM10) from stations (not in the archive tables yet).
- Each hindcast run now stores forecast ventilation (boundary-layer height × 10 m wind) per city and hour — needed for the second target, weather only — alternative: re-read weather files at scoring time.
- Station archive download retries 500/503 and connection errors up to 4 times with backoff — the OpenAQ S3 archive returned a 500 mid-run and killed the whole fetch — alternative: skip failed days (would silently drop measurements).
- Re-score kept the thresholds and both targets unchanged; result (0 of 4 useful) published as is — rules were fixed before results — alternative: none considered.
- Smoke age kept at 5 days — 7 days on 3 sample days added 0–16% smoke for +35% run time — alternative: 7 days.
- Emission per detection still unchanged after the season check (about 2–5× below one inventory) — the inventory scope is not yet checked, and raising emissions alone cannot fix timing skill — alternative: scale up now.
- Third test target, smoke tracers, fixed 2026-11-18 before any tracer result was seen: (a) CO change (city median of reference stations, mg/m³), fireworks days out, ventilation change removed as in the second target; (b) fine fraction PM2.5/PM10 change (per station-hour ratio, city median), fireworks days out, no ventilation removal (dilution cancels in a ratio). Same thresholds (AUC ≥ 0.65, change-corr 90% range above zero). Reported as extra tables; the map verdict stays on the weather-adjusted PM2.5 target — total PM2.5 change mixes in traffic, dust and still air; CO and the fine fraction rise with smoke and fall with dust — alternative: levoglucosan or black carbon (not in public archives).
- OpenAQ CO labelled ppb is treated as mg/m³ when the station median is below 50 (CPCB stations report mg/m³; XKDR has the same stations in mg/m³), otherwise converted from ppb (× 0.001145) — the label and values disagree — alternative: drop OpenAQ CO (loses 2025 CPCB stations).
- Airport METAR wind (Iowa Environmental Mesonet archive; public domain, attribution asked) used only as a diagnostic reference for the GFS wind, not as a model input — CPCB station wind sensors disagree with each other by up to 325° — alternative: IMD surface observations (no free archive found).
- Lagged-cycle spread check, fixed 2026-11-27 before any result: every 2024–2025 hindcast run gets a second member, the same fires (point-in-time) moved by the GFS cycle 24 h older (the archive has one 06Z cycle a day, so 2 members, not 3). Spread = |member 0 − member 1| ÷ their mean, 24 h simulated smoke, lead day 1, per city. Questions: (a) are right-wind days (airport METAR within 45°) lower-spread? (b) is the change corr. on the lower half of spread days above that on the upper half? A spread rule goes on the map only if (b) holds pooled over Delhi, Amritsar and Lucknow with permutation p < 0.05 — SPEC §4 asks for uncertainty from neighbouring cycles; testing it before showing it — alternative: GEFS ensemble (not in SPEC data sources).
- Lagged-cycle spread fails its pre-set rule (pooled gap +0.02, p = 0.45), so the map shows no spread-based trust signal and keeps "not reliable here" — neighbouring cycles share the miss — alternative: show spread anyway as "simulated uncertainty" (rejected: untested meaning).
- Boundaries follow Government of India maps (Natural Earth India point-of-view countries; PoK and Gilgit-Baltistan in the J&K and Ladakh UTs, Aksai Chin, Shaksgam and Siachen in Ladakh, as on the 2019 Survey of India map); no "disputed" class. Old hindcast smoke tagged disputed (1.4% of fire smoke) folded into India, which is exact since every such area in the domain is Indian on that map — the user asked for the Indian official view and no "disputed" label — alternative: UN map (dotted J&K line = still marked as not agreed; rejected) or Survey of India data (licence terms not checked).
- Stage 3b land cover: ESA WorldCover 10 m 2021 v200 (CC BY 4.0, AWS open data, no account) read at its built-in 40 m overview and kept as class shares on a 0.004° grid (~400 m, one VIIRS pixel; 7.9 MB) — clear licence for a public map; the C: disk has ~4 GB free, too little for the 10 m tiles — alternative: ISRO Bhuvan LULC 1:50K (2015–16; approved download, non-transferable licence), to be used only as an internal cross-check once the user's request is approved (user chose "both", 2026-11-28).
- Fire label: cluster pixel share ≥ 50% cropland in 15 Sep–15 Dec or 1 Apr–31 May → "likely crop-residue burning"; cropland off season → "unknown"; ≥ 50% tree/shrub/grass → "forest / scrub"; else "unknown"; the basis text is stored with every label; never "deliberate", never a person or farm — STAGES 3b — alternative: a trained classifier (no labelled Indian fire-type data).
- PM2.5 emission factor by fire type: crop as before (central 7.13 g/kg); forest / scrub 12.6 (mean of Andreae 2019 savanna/grassland 6.7 and temperate forest 18.5); unknown 9.87 (mean of the two); crop factor where there is no land cover. Set in `fires.load`, so live runs and future hindcasts both use it. Stored 2024–2025 hindcasts not re-run: the change is +3.4% (2024) and +5.0% (2025) of season emission (88–92% of fire pixels are crop), small next to the 2–5× emission gap, and the scores are rank-based — STAGES 3b "crop factors only for crop fires" — alternative: re-run 122 hindcast days (~6 h).
- Fire-type hand-check: 30 clusters of the 28 Nov 2026 live run (10 per label, random seed 0), judged blind (labels hidden, order shuffled) from Sentinel-2 cloudless 2021 imagery (EOX, CC BY-NC-SA 4.0; viewed only, not stored in the repo) by the assistant, not by a field expert; result in `docs/handcheck_fire_type.csv` — STAGES 3b done-criterion — alternative: field visits or ISRO Bhuvan LULC (pending the user's request).
- Fire ingest fills any missing day of the last 45 (FIRE_HISTORY_DAYS) before the normal 4-day fetch, stored as backfill with today's fetch time (point-in-time safe) — the hot-spot rule needs 45 days and the ingest had gaps — alternative: a separate scheduled backfill job.
- Six-wind-level test, fixed 2026-11-29 before any result: GFS winds and heights at 975, 950, 925, 900, 850 and 700 hPa (was 925/850/700) for both hindcast seasons, files replaced in place (C: has ~2 GB free; the user chose "overwrite" plus Databricks). Everything else as the stored hindcasts, except the fire-type emission factors added the day before (+3–5% emission, rank effect expected small; stated, not separated). Rule: keep six levels if the weather-adjusted change corr. (lead day 1) rises in at least 5 of the 8 city-seasons AND its mean over the 8 rises by at least 0.05 (baseline mean 0.04); otherwise go back to three levels. Verdicts still by the Stage 3 rule (AUC ≥ 0.65 and change-corr. 90% range above 0) — the 10 m to 925 hPa gap (~750 m) is where night-time smoke travels — alternative: GFS 1000 hPa as well (under ground in much of the domain).
- Databricks for parallel hindcasts brought forward from v3 at the user's request (2026-11-29), because the laptop disk is nearly full; same code, inputs exported from Postgres, results loaded back — alternative: wait for v3.
- Six-wind-level result (2026-12-01): fails the rule fixed on 2026-11-29. Weather-adjusted change corr. (lead day 1) rose in 2 of 8 city-seasons (Delhi 2024 0.14→0.15, Delhi 2025 0.21→0.24), and the mean fell from 0.04 to 0.03. The model goes back to three levels (MODEL_LEVELS in sim/constants.py); the GFS files keep all six (a superset, so nothing is re-downloaded), and both seasons are re-run with three levels so the stored hindcasts match the model. Alternative: keep six for Delhi only (rejected: a per-city choice made after seeing results).
- GRAP documents from caqm.nic.in's public JSON feed (the one its own pages call), read slowly; the user allowed it after a first block (2026-12-01) — alternative: manual PDF download.
- Local OCR with RapidOCR in a separate Python 3.13 env, not Tesseract: no sudo for system packages and onnxruntime has no Python 3.15 wheel — alternative: send page images to the vision model (costs trial credits, sends more to a trial endpoint).
- LLM: NVIDIA nvidia/nemotron-3.5-lightning-30b-a3b, thinking off (with thinking on it spent all 800 tokens of a trivial reply thinking); temperature 0; replies cached by hash — alternative: nemotron-3-ultra (slower, more credits).
- Trust rule: a field counts only if its quote is on the cited page (rapidfuzz partial_ratio ≥ 90 on normalised text, set before the hand-check; wrong page numbers are moved to the one page that matches) — alternative: model self-rated confidence (not checkable).
- Hand-check protocol: first random 20 (seed 0) used to find errors and fix the prompt; accuracy reported on a second random 20 (seed 1, disjoint, includes orders with no extracted action) — alternative: report the first 20 after the fix (biased).
- Schedules read 2 pages at a time, stage carried from printed headings, address pages (≥5 PIN codes or "Copy also to") skipped — alternative: 4-page chunks (stopped early, missed Stage IV; read distribution lists as actions).

## Speed-up before Stage 5 (2026-12-01)
- Weather lookup: blend the two forecast hours over the whole grid once per time step, then 4 corner lookups per particle that fetch u, v, divergence for both bracketing levels at once; regular lat/lon axes indexed by arithmetic, not searchsorted. Wind lookup 200 → 75 ms and boundary-layer height 57 → 10 ms per 200k particles; one hindcast day 126 → about 100 s. Same physics; one test day (2025-11-10) differs from before by at most 0.01% (rounding order), so docs/validation.md was not re-run — alternative: numba kernel (no Python 3.15 wheel yet) or float32 fields (larger rounding change).

## Stage 5 — GRAP Ahead (pre-registered 2026-12-01, before any model was fitted)
- Target: highest GRAP stage in force in Delhi-NCR at the end of IST day d+1, d+2, d+3, from the extracted CAQM orders; invoke k raises the stage to k, revoke k lowers it to k-1. Orders checked by hand where the extraction was wrong (model/grap_label_fixes.csv, 4 orders in the backtest window) — alternative: verified rows only (would drop real stage changes).
- Backtest window: the 122 hindcast days (1 Oct – 30 Nov 2024 and 2025), the only days with simulated smoke and forecast ventilation — alternative: Dec–Jan too, after more hindcasts.
- Model: one cumulative logit (stage ≥ k), shared slopes, L2 1.0, features: stage in force yesterday, Delhi reference-station PM2.5 over the last 24 h, CAMS PM2.5, simulated fire smoke and ventilation on the target day, lead. Out-of-sample by leaving out one week at a time with a 3-day gap — alternative: leave one season out (2025 has no Stage IV, so stage IV can't be learnt from it).
- Baselines: persistence (yesterday's stage stays) and CAMS-AQI threshold (CAMS day-mean PM2.5 -> CPCB AQI -> GRAP stage band).
- Ship rule: the model ships only if its Brier score, pooled over stages and leads, is lower than the best baseline's AND the 90% week-block bootstrap interval of the difference is below 0. Otherwise the best baseline ships, and the page says so.
- Result: model 0.055 vs persistence 0.050 Brier (difference +0.005, 90% −0.017 to +0.034) -> persistence ships, as pre-registered. Shown probability for persistence = backtest frequency of the stage still (or newly) in force at that lead, labelled in sample — alternative: 0/100%, which overstates certainty.
- Live outlook stale rule follows the shipped method: persistence needs only the CAQM order list (checked within 24 h); the model would need fresh GFS, fires, stations and CAMS — alternative: one rule for both (would flag persistence stale for inputs it does not use).
- In-city hot spots use measured stations only, ranked per station with no interpolation; a station speaks for 5 km — alternative: kriging a surface, rejected (too few stations outside Delhi, would invent values).
- Reference monitors and low-cost sensors are ranked in separate lists so a faulty low-cost sensor cannot top the "worst" list — alternative: one list with a label only.
- City radius 35 km for Delhi (NCR core towns), 20 km elsewhere — alternative: city boundary polygons (not in the data yet).
- LangGraph reader keeps the Stage 4 prompt unchanged so the comparison measures only the check-and-fix loop — alternative: a new prompt (would mix two changes).
- Uncertain fields are dropped to the review CSV rather than kept (an AQI equal to a stage bound is not shown) — alternative: keep them flagged, as Stage 4 did; costs two real 401 readings on the test set.
- Daily brief: the LLM only words numbers we computed; a deterministic checker rejects any number not in the facts, with a fixed template as fallback — alternative: template only (safe but stiff), or free LLM text (unverifiable).
- Brief uses the same measured value as the city card (median of readings in the city box, last 6 h) so the two never disagree.
- In-app Q&A is search-only (no LLM): user questions are user data and never go to the trial endpoint — alternative: a paid production provider (needs approval, Stage 8) or fixed question buttons.
- Questions are sent by POST so they never appear in access logs, and are not stored.
- Claim checker uses fixed rules against the ledger, no LLM; claims about the share of ALL pollution are always "can't tell" because fire-smoke amounts are not validated — alternative: rate them against the simulated amounts (would call true claims false).
- Claim ratings are drafts until a person approves; re-rating with a different result clears the approval.
- OAQ data only via API access granted by the OAQ team, not by scraping its gated site, because we respect each source's terms — alternative: pull from its session-signed URLs (breaks their access rules).
- Alerts fire on a stage change in a CAQM order, not on the outlook, because the outlook ships "stage stays" and never warns ahead — alternative: alert when P(higher stage) crosses a threshold (would never fire).
- Alert text is a fixed template (EN/HI), not LLM-written, so every number and page is exact — alternative: LLM draft + checker as in the brief (slower, can still drift).
- Hindi alerts give the rule count and page, not the rule text, because no checked Hindi rule text exists — alternative: machine translation (unchecked).
- Web Push with VAPID via pywebpush (free, open source), no third-party chat app — alternative: Firebase Cloud Messaging SDK (Google account, extra client code).
