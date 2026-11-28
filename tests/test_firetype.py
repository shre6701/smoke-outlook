from datetime import datetime

import numpy as np

from ingest import landcover
from sim import firetype as ft


def test_label_needs_cropland_majority_and_season_never_says_who():
    oct_ = datetime(2025, 10, 30)
    assert ft.label(0.9, 0.1, oct_)[0] == ft.CROP
    assert ft.label(0.9, 0.1, datetime(2025, 7, 1))[0] == ft.UNKNOWN  # cropland, off season
    assert ft.label(0.1, 0.8, oct_)[0] == ft.WILD
    assert ft.label(0.4, 0.4, oct_)[0] == ft.UNKNOWN
    assert ft.label(np.nan, np.nan, oct_) == (ft.UNKNOWN, "no land-cover data here")
    kind, basis = ft.label(0.9, 0.1, oct_)
    assert "90% of fire pixels on cropland" in basis and "30 Oct" in basis
    for word in ("deliberate", "farmer", "illegal"):
        assert word not in (kind + basis).lower()
    assert ft.in_season(datetime(2025, 9, 15)) and not ft.in_season(datetime(2025, 9, 14))
    assert ft.in_season(datetime(2025, 12, 15)) and not ft.in_season(datetime(2025, 12, 16))


def test_cluster_share_is_pixel_weighted_and_skips_missing_cells():
    cluster = np.array([0, 0, 1, 1])
    pixels = np.array([3.0, 1.0, 2.0, 2.0])
    at = {"crop": np.array([1.0, 0.0, np.nan, np.nan]), "wild": np.array([0.0, 1.0, np.nan, 0.5])}
    crop, wild = ft.cluster_shares(cluster, pixels, at, 2)
    assert crop[0] == 0.75 and np.isnan(crop[1])
    assert wild[0] == 0.25 and wild[1] == 0.5


def test_land_cover_lookup_rows_run_north_to_south(tmp_path):
    p = tmp_path / "lc.npz"
    crop = np.zeros((2, 3), np.uint8)
    crop[0, 2] = 80  # north-east cell
    np.savez(p, seen=np.ones((2, 3), bool), west=70.0, north=34.0, cell=1.0,
             crop=crop, wild=np.zeros_like(crop), built=np.zeros_like(crop))
    lc = landcover.LandCover(p)
    got = lc.at([72.5, 72.5, 60.0], [33.5, 32.5, 33.5])["crop"]
    assert got[0] == 0.8 and got[1] == 0.0 and np.isnan(got[2])


def test_emission_factor_follows_the_label_and_stays_crop_without_land_cover(monkeypatch, tmp_path):
    from sim import constants as c
    from sim.fires import Fires, emission_area_kg

    p = tmp_path / "lc.npz"
    crop = np.array([[90, 0]], np.uint8)  # west cell cropland, east cell forest
    np.savez(p, seen=np.ones((1, 2), bool), west=70.0, north=34.0, cell=1.0,
             crop=crop, wild=100 - crop, built=np.zeros_like(crop))
    monkeypatch.setattr(landcover, "PATH", p)
    night = np.datetime64("2025-10-30T20:00")  # 01:30 IST, not a day fire
    f = Fires(cluster=np.array([0, 1]), lon=np.array([70.5, 71.5]), lat=np.array([33.5, 33.5]),
              observed=np.array([night, night]), frp=np.array([5.0, 5.0]),
              pixels=np.array([1.0, 1.0]))
    ft.assign(f)
    assert [k for k, _ in f.labels] == [ft.CROP, ft.WILD]
    assert f.area_kg[0] == emission_area_kg(1, c.EF_PM25_CENTRAL)
    assert f.area_kg[1] == emission_area_kg(1, c.EF_PM25_WILD_CENTRAL)

    monkeypatch.setattr(landcover, "PATH", tmp_path / "missing.npz")
    g = Fires(cluster=np.array([0]), lon=np.array([70.5]), lat=np.array([33.5]),
              observed=np.array([night]), frp=np.array([5.0]), pixels=np.array([1.0]))
    ft.assign(g)
    assert g.area_kg[0] == emission_area_kg(1)  # no land cover: crop factor, label "unknown"
