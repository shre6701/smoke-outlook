"""Stage 6b: in-city hot spots from live station readings (SPEC §2 item 7).

Measured PM2.5 only (all sources of pollution), never the smoke model: its 0.1° grid is too
coarse to say which part of a city is worse. No values are painted between stations.

    uv run python -m model.city_air            # coverage table per city (markdown)

History: every live ingest stores each station's latest reading (station_reading keeps all
of them), so running `uv run python -m ingest.run --only openaq --every 60` keeps an hourly
history.
"""

import argparse
import math
from datetime import UTC, datetime

from ingest import config, db
from ingest.config import STALE_HOURS

RADIUS_KM = {"Delhi": 35.0}  # Delhi covers NCR's core towns (Gurugram, Noida, Ghaziabad)
DEFAULT_RADIUS_KM = 20.0
NEAR_KM = 5.0  # a station speaks for its own area only up to this distance
THIN_REFERENCE = 3  # fewer fresh reference monitors than this: coverage is thin
NAQI_SRC = "https://www.pib.gov.in/newsite/printrelease.aspx?relid=110654"

# India's National Air Quality Index ranges for PM2.5 (24-hour average, µg/m³). The guidance is
# a plain-language reading of the index's health statements; it is general, not medical advice.
BANDS = [
    (30, "Good", "#4caf7a",
     "Air is fine. Normal outdoor activity.",
     "हवा ठीक है। बाहर सामान्य गतिविधि करें।"),
    (60, "Satisfactory", "#a3c853",
     "Fine for most people. Sensitive people: watch for coughing or breathlessness.",
     "ज़्यादातर लोगों के लिए ठीक। संवेदनशील लोग खाँसी या साँस फूलने पर ध्यान दें।"),
    (90, "Moderately polluted", "#f1c232",
     "People with asthma or heart disease, children and older adults: cut long or heavy "
     "outdoor exercise.",
     "दमा या दिल के रोगी, बच्चे और बुज़ुर्ग: बाहर लंबी या भारी कसरत कम करें।"),
    (120, "Poor", "#f08a34",
     "Everyone: cut long outdoor exercise. Sensitive people: avoid it.",
     "सभी: बाहर लंबी कसरत कम करें। संवेदनशील लोग इससे बचें।"),
    (250, "Very poor", "#e04b3f",
     "Avoid outdoor exercise. Sensitive people: stay indoors as much as you can and keep "
     "windows shut at the worst hours.",
     "बाहर कसरत न करें। संवेदनशील लोग जितना हो सके घर के अंदर रहें और सबसे ख़राब समय "
     "खिड़कियाँ बंद रखें।"),
    (math.inf, "Severe", "#b0306a",
     "Everyone: avoid outdoor activity. Follow official advisories.",
     "सभी: बाहर की गतिविधि से बचें। सरकारी सलाह का पालन करें।"),
]  # fmt: skip


def band(pm: float) -> dict:
    for top, name, colour, en, hi in BANDS:
        if pm <= top:
            return {"name": name, "colour": colour, "en": en, "hi": hi}
    raise ValueError(pm)


def radius_km(city: str) -> float:
    return RADIUS_KM.get(city, DEFAULT_RADIUS_KM)


def latest_near(conn, city: str, now: datetime) -> list[dict]:
    """Latest PM2.5 reading of every station within the city radius (last 7 days)."""
    lat, lon = config.RECEPTORS[city]
    rows = conn.execute(
        """
        SELECT DISTINCT ON (s.source, s.station_id) s.source, s.station_id, s.name, s.provider,
               s.is_reference, ST_X(s.geom), ST_Y(s.geom), r.value, r.observed_at,
               ST_Distance(s.geom::geography, ST_MakePoint(%(lon)s, %(lat)s)::geography) / 1000
        FROM station s JOIN station_reading r USING (source, station_id)
        WHERE r.parameter = 'pm25' AND r.observed_at <= %(now)s AND r.published_at <= %(now)s
          AND r.observed_at > %(now)s - interval '7 days'
          AND ST_DWithin(s.geom::geography, ST_MakePoint(%(lon)s, %(lat)s)::geography, %(m)s)
        ORDER BY s.source, s.station_id, r.observed_at DESC
        """,
        {"lat": lat, "lon": lon, "now": now, "m": radius_km(city) * 1000},
    ).fetchall()
    return [station_row(r, now) for r in rows]


def station_row(r, now: datetime) -> dict:
    source, sid, name, provider, ref, lon, lat, pm, t, dist = r
    age = (now - t).total_seconds() / 3600
    return {
        "source": source, "station_id": sid, "name": name or sid, "provider": provider,
        "reference": bool(ref), "lon": round(lon, 4), "lat": round(lat, 4),
        "pm25": round(float(pm), 1), "observed_at": t.isoformat(), "age_h": round(age, 1),
        "fresh": age <= STALE_HOURS["stations_in"], "km": round(float(dist), 1),
    }  # fmt: skip


def rank(stations: list[dict]) -> dict:
    """Fresh stations worst-first, reference monitors and low-cost sensors apart; stale last."""
    fresh = sorted((s for s in stations if s["fresh"]), key=lambda s: -s["pm25"])
    for s in fresh:
        s["band"] = band(s["pm25"])
    return {
        "reference": [s for s in fresh if s["reference"]],
        "low_cost": [s for s in fresh if not s["reference"]],
        "stale": sorted((s for s in stations if not s["fresh"]), key=lambda s: s["age_h"]),
    }


def area_covered(city: str, stations: list[dict], step_km: float = 1.0) -> float:
    """Share of the city circle within NEAR_KM of a fresh station (0–1)."""
    lat0, lon0 = config.RECEPTORS[city]
    R = radius_km(city)
    kx = 111.32 * math.cos(math.radians(lat0))
    pts = [((s["lon"] - lon0) * kx, (s["lat"] - lat0) * 111.32) for s in stations if s["fresh"]]
    n = hit = 0
    k = int(R / step_km)
    for i in range(-k, k + 1):
        for j in range(-k, k + 1):
            x, y = i * step_km, j * step_km
            if x * x + y * y > R * R:
                continue
            n += 1
            hit += any((x - a) ** 2 + (y - b) ** 2 <= NEAR_KM**2 for a, b in pts)
    return hit / n if n else 0.0


def coverage(city: str, stations: list[dict]) -> dict:
    fresh = [s for s in stations if s["fresh"]]
    ref = [s for s in fresh if s["reference"]]
    ages = sorted(s["age_h"] for s in fresh)
    share = area_covered(city, stations)
    thin = []
    if len(ref) < THIN_REFERENCE:
        thin.append(f"only {len(ref)} fresh reference monitor{'s' * (len(ref) != 1)}")
    if share < 0.5:
        thin.append(f"{share:.0%} of the city is within {NEAR_KM:g} km of a fresh station")
    if len(fresh) < len(stations):
        thin.append(f"{len(stations) - len(fresh)} station(s) not reporting")
    return {
        "radius_km": radius_km(city), "stations": len(stations), "fresh": len(fresh),
        "fresh_reference": len(ref), "fresh_low_cost": len(fresh) - len(ref),
        "median_age_h": ages[len(ages) // 2] if ages else None,
        "area_within_near_km": round(share, 2), "near_km": NEAR_KM,
        "thin": thin,
    }  # fmt: skip


def city_air(conn, city: str, now: datetime | None = None) -> dict:
    now = now or datetime.now(UTC)
    stations = latest_near(conn, city, now)
    return {
        "city": city, "as_of": now.isoformat(), **rank(stations),
        "coverage": coverage(city, stations),
        "bands": [{"up_to": None if math.isinf(t) else t, "name": n, "colour": c, "en": e, "hi": h}
                  for t, n, c, e, h in BANDS],
        "note": "Measured PM2.5, all pollution sources; each station's latest reading within "
                f"{STALE_HOURS['stations_in']:g} h. Bands are India's National Air Quality Index "
                "ranges for a 24-hour average, so a one-hour value is a guide, not the official "
                f"index. No values are drawn between stations; a station speaks for about "
                f"{NEAR_KM:g} km around it. Low-cost sensors are less accurate.",
        "source": "OpenAQ v3 (CPCB and other monitors, low-cost networks)",
        "naqi_source": NAQI_SRC,
    }  # fmt: skip


def coverage_table(conn, now: datetime | None = None) -> str:
    now = now or datetime.now(UTC)
    out = [f"Station coverage, {now:%Y-%m-%d %H:%M} UTC (fresh = reading within "
           f"{STALE_HOURS['stations_in']:g} h)", "",
           "| City | Radius | Stations | Fresh ref. | Fresh low-cost | Median age | "
           f"Area within {NEAR_KM:g} km | Thin |", "|---|---|---|---|---|---|---|---|"]  # fmt: skip
    for city in config.RECEPTORS:
        c = coverage(city, latest_near(conn, city, now))
        age = "–" if c["median_age_h"] is None else f"{c['median_age_h']:.1f} h"
        out.append(f"| {city} | {c['radius_km']:g} km | {c['stations']} | {c['fresh_reference']} "
                   f"| {c['fresh_low_cost']} | {age} | {c['area_within_near_km']:.0%} | "
                   f"{'; '.join(c['thin']) or 'no'} |")  # fmt: skip
    return "\n".join(out)


def main() -> None:
    argparse.ArgumentParser(description=__doc__).parse_args()
    with db.connect() as conn:
        print(coverage_table(conn))


if __name__ == "__main__":
    main()
