"""Country and region boundaries from Natural Earth (public domain), in India's official view.

Countries come from Natural Earth's India point-of-view file, which follows the boundaries on
Government of India maps: all of Jammu and Kashmir and Ladakh lie in India. Regions are Natural
Earth states/provinces; the areas India shows inside Jammu and Kashmir or Ladakh are added to
those two union territories (as on the Survey of India map of 2019), and other countries'
regions are cut back to their India-view border. Nothing is labelled "disputed".
Natural Earth lines are approximate (1:10m); this is not a Survey of India map.
"""

import json

from ingest import config
from ingest.http import get

BASE = "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/"
# kind -> (file, name property, code property, note property)
FILES = {
    "country": ("ne_10m_admin_0_countries_ind", "NAME", "ISO_A2", None),
    "region": ("ne_10m_admin_1_states_provinces", "name", "iso_a2", None),
}
# Natural Earth area (admin-0 "disputed areas" file, used only for its shapes) -> the Indian
# union territory it belongs to on the Government of India map.
INDIA_UT = {
    "Azad Kashmir": "Jammu and Kashmir",
    "Gilgit-Baltistan": "Ladakh",
    "Aksai Chin": "Ladakh",
    "Shaksam Valley": "Ladakh",
    "Siachen Glacier": "Ladakh",
}
AREAS = "ne_10m_admin_0_disputed_areas"
PLACES = "ne_10m_populated_places_simple"
PAD = 4.0
DIR = config.DATA_DIR / "boundaries"


def _bbox(geom: dict) -> tuple[float, float, float, float]:
    def points(c):
        if isinstance(c[0], int | float):
            yield c
        else:
            for part in c:
                yield from points(part)

    xs, ys = zip(*[(pt[0], pt[1]) for pt in points(geom["coordinates"])], strict=True)
    return min(xs), min(ys), max(xs), max(ys)


def near_domain(geom: dict) -> bool:
    w, s, e, n = _bbox(geom)
    return not (
        e < config.WEST - PAD or w > config.EAST + PAD
        or n < config.SOUTH - PAD or s > config.NORTH + PAD
    )  # fmt: skip


def _clip_regions(cur) -> None:
    """Cut each region back to its own country's shape, so no region crosses a border."""
    cur.execute(
        "UPDATE boundary r SET geom = ST_Multi(ST_CollectionExtract("
        "ST_Intersection(ST_MakeValid(r.geom), ST_MakeValid(c.geom)), 3)) "
        "FROM boundary c WHERE r.kind = 'region' AND c.kind = 'country' AND c.code = r.code "
        "AND NOT ST_CoveredBy(r.geom, c.geom)"
    )
    cur.execute("DELETE FROM boundary WHERE kind = 'region' AND ST_IsEmpty(geom)")


def _retag(conn) -> None:
    """Once, after replacing the old boundaries that had a "disputed" class: re-tag stored
    fire clusters, and fold hindcast smoke tagged "disputed" into India (every such area
    near the domain is in India on the Government of India map)."""
    if conn.execute("SELECT to_regclass('sim_cluster')").fetchone()[0]:
        conn.execute(
            "UPDATE sim_cluster s SET country = p.country, region = p.region "
            "FROM sim_cluster t CROSS JOIN LATERAL place_of(t.geom) p "
            "WHERE s.run_id = t.run_id AND s.cluster_id = t.cluster_id"
        )
    if conn.execute("SELECT to_regclass('hindcast_source')").fetchone()[0]:
        conn.execute(
            "INSERT INTO hindcast_source AS h "
            "SELECT run_id, receptor, valid_at, 'IN', pm25_ugm3, pm25_assumed_ugm3 "
            "FROM hindcast_source WHERE country = 'disputed' "
            "ON CONFLICT (run_id, receptor, valid_at, country) DO UPDATE SET "
            "pm25_ugm3 = h.pm25_ugm3 + EXCLUDED.pm25_ugm3, "
            "pm25_assumed_ugm3 = h.pm25_assumed_ugm3 + EXCLUDED.pm25_assumed_ugm3"
        )
        conn.execute("DELETE FROM hindcast_source WHERE country = 'disputed'")


def ingest(conn) -> tuple[str, int, str]:
    have = conn.execute(
        "SELECT (SELECT count(*) FROM boundary), (SELECT count(*) FROM place), "
        "(SELECT count(*) FROM boundary WHERE kind NOT IN ('country', 'region'))"
    )
    n_boundary, n_place, n_old = have.fetchone()
    if n_boundary and n_place and not n_old:
        return "ok", 0, "already loaded"
    conn.execute("DELETE FROM boundary")
    conn.execute("DELETE FROM place")
    DIR.mkdir(parents=True, exist_ok=True)
    new = 0
    with conn.cursor() as cur:
        for kind, (name, p_name, p_code, p_note) in FILES.items():
            path = DIR / f"{name}.geojson"
            if not path.exists():
                path.write_bytes(get(BASE + path.name, timeout=300).content)
            for f in json.loads(path.read_text())["features"]:
                geom, props = f.get("geometry"), f["properties"]
                if not geom or not near_domain(geom):
                    continue
                cur.execute(
                    "INSERT INTO boundary (kind, name, code, note, geom) VALUES "
                    "(%s, %s, %s, %s, ST_Multi(ST_SetSRID(ST_GeomFromGeoJSON(%s), 4326)))",
                    (kind, props.get(p_name), props.get(p_code) if p_code else None,
                     props.get(p_note) if p_note else None, json.dumps(geom)),
                )  # fmt: skip
                new += 1
        path = DIR / f"{AREAS}.geojson"
        if not path.exists():
            path.write_bytes(get(BASE + path.name, timeout=300).content)
        for f in json.loads(path.read_text())["features"]:
            ut = INDIA_UT.get(f["properties"].get("BRK_NAME"))
            if ut and f.get("geometry"):
                cur.execute(
                    "UPDATE boundary SET geom = ST_Multi(ST_CollectionExtract(ST_Union(geom, "
                    "ST_MakeValid(ST_SetSRID(ST_GeomFromGeoJSON(%s), 4326))), 3)) "
                    "WHERE kind = 'region' AND code = 'IN' AND name = %s",
                    (json.dumps(f["geometry"]), ut),
                )
        _clip_regions(cur)
    path = DIR / f"{PLACES}.geojson"
    if not path.exists():
        path.write_bytes(get(BASE + path.name, timeout=300).content)
    places = 0
    with conn.cursor() as cur:
        for f in json.loads(path.read_text())["features"]:
            lon, lat = f["geometry"]["coordinates"][:2]
            props = f["properties"]
            if not near_domain({"coordinates": [lon, lat]}) or not props.get("pop_max"):
                continue
            cur.execute(
                "INSERT INTO place (name, pop_max, geom) VALUES (%s, %s, "
                "ST_SetSRID(ST_MakePoint(%s, %s), 4326))",
                (props.get("name"), int(props["pop_max"]), lon, lat),
            )
            places += 1
    if n_old:
        _retag(conn)
    conn.commit()
    return "ok", new + places, f"{new} Natural Earth shapes and {places} places near the domain"
