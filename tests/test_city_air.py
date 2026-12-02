"""Stage 6b: AQI bands, worst-first ranking, stale handling and area coverage."""

from ingest import config
from model import city_air as ca


def _s(name, pm, fresh=True, ref=True, dlat=0.0, age=1.0):
    lat, lon = config.RECEPTORS["Delhi"]
    return {"name": name, "pm25": pm, "fresh": fresh, "reference": ref, "age_h": age,
            "lat": lat + dlat, "lon": lon}  # fmt: skip


def test_bands_follow_naqi_pm25_ranges():
    assert ca.band(30)["name"] == "Good" and ca.band(30.1)["name"] == "Satisfactory"
    assert ca.band(250)["name"] == "Very poor" and ca.band(251)["name"] == "Severe"
    assert all(ca.band(v)["hi"] for v in (10, 50, 80, 100, 200, 400))


def test_rank_worst_first_keeps_low_cost_and_stale_apart():
    r = ca.rank([_s("a", 80), _s("b", 300), _s("c", 500, ref=False), _s("d", 900, fresh=False)])
    assert [s["name"] for s in r["reference"]] == ["b", "a"]
    assert [s["name"] for s in r["low_cost"]] == ["c"]
    assert [s["name"] for s in r["stale"]] == ["d"] and "band" not in r["stale"][0]


def test_coverage_counts_only_fresh_stations_near_enough():
    assert ca.area_covered("Delhi", [_s("x", 100, fresh=False)]) == 0.0
    one = ca.area_covered("Delhi", [_s("x", 100)])
    assert abs(one - (ca.NEAR_KM / ca.radius_km("Delhi")) ** 2) < 0.03  # one 5 km disc
    c = ca.coverage("Delhi", [_s("x", 100)])
    assert c["fresh_reference"] == 1 and any("reference" in t for t in c["thin"])
