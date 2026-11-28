"""What burned: a label per fire cluster from land cover and season (Stage 3b).

A satellite shows where something hot burned, not who lit it or why: labels say what the
ground is, never "deliberate", never a person or a farm.

Basis: share of the cluster's fire pixels (pixel-weighted) on cropland or on tree / shrub /
grass in ESA WorldCover 2021 (ingest/landcover.py), and the month of the latest fire.
"""

from datetime import datetime

import numpy as np

from sim import constants as c

CROP = "likely crop-residue burning"
WILD = "forest / scrub"
INDUSTRIAL = "industrial (permanent hot spot)"
UNKNOWN = "unknown"
MAJORITY = 0.5

# Assumption: the two residue-burning seasons of north-west India, wide enough to include
# early and late burning: paddy (kharif) residue 15 Sep - 15 Dec, wheat (rabi) residue
# 1 Apr - 31 May. A cropland fire outside them stays "unknown" (could be other burning).
SEASONS = (((9, 15), (12, 15)), ((4, 1), (5, 31)))


def in_season(t: datetime) -> bool:
    md = (t.month, t.day)
    return any(a <= md <= b for a, b in SEASONS)


def label(crop: float, wild: float, when: datetime) -> tuple[str, str]:
    """(label, basis) for one cluster. crop and wild are pixel shares 0..1 (nan = no data)."""
    if not np.isfinite(crop):
        return UNKNOWN, "no land-cover data here"
    shares = f"{crop:.0%} of fire pixels on cropland, {wild:.0%} on tree/shrub/grass"
    if crop >= MAJORITY and in_season(when):
        return CROP, f"{shares}; {when:%d %b} is in a residue-burning season"
    if crop >= MAJORITY:
        return UNKNOWN, f"{shares}; {when:%d %b} is outside the residue-burning seasons"
    if wild >= MAJORITY:
        return WILD, shares
    return UNKNOWN, f"{shares}; no land cover is a majority"


def cluster_shares(cluster: np.ndarray, pixels: np.ndarray, at: dict, n: int):
    """Pixel-weighted crop and wild share per cluster; at = LandCover.at(lon, lat) per event."""
    out = {}
    for g in ("crop", "wild"):
        v = at[g]
        ok = np.isfinite(v)
        num = np.bincount(cluster[ok], weights=(v * pixels)[ok], minlength=n)
        den = np.bincount(cluster[ok], weights=pixels[ok], minlength=n)
        with np.errstate(invalid="ignore", divide="ignore"):
            out[g] = np.where(den > 0, num / den, np.nan)
    return out["crop"], out["wild"]


EF = {CROP: c.EF_PM25_CENTRAL, WILD: c.EF_PM25_WILD_CENTRAL, UNKNOWN: c.EF_PM25_UNKNOWN_CENTRAL}


def classify(fires):
    """(crop share, wild share, [(label, basis)]) per cluster; shares nan without land cover."""
    from datetime import UTC

    from ingest import landcover

    n = fires.n_clusters
    if landcover.PATH.exists() and n:
        at = landcover.LandCover().at(fires.lon, fires.lat)
        crop, wild = cluster_shares(fires.cluster, fires.pixels, at, n)
    else:
        crop = wild = np.full(n, np.nan)
    last = np.full(n, np.datetime64("1970-01-01"), "datetime64[s]")
    np.maximum.at(last, fires.cluster, fires.observed)
    out = [label(crop[k], wild[k], last[k].astype(datetime).replace(tzinfo=UTC))
           for k in range(n)]  # fmt: skip
    return crop, wild, out


def assign(fires):
    """Set the per-event emission factor from each cluster's label (crop factor if unknown
    land cover); also keeps the labels on the object for the run to store."""
    crop, wild, labels = classify(fires)
    if not labels:
        return fires
    per_cluster = np.where(np.isfinite(crop), [EF[k] for k, _ in labels], c.EF_PM25_CENTRAL)
    fires.ef = per_cluster[fires.cluster]
    fires.labels, fires.crop_share, fires.wild_share = labels, crop, wild
    return fires
