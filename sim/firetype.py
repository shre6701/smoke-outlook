"""What burned: a label per fire cluster from land cover and season (Stage 3b).

A satellite shows where something hot burned, not who lit it or why: labels say what the
ground is, never "deliberate", never a person or a farm.

Basis: share of the cluster's fire pixels (pixel-weighted) on cropland or on tree / shrub /
grass in ESA WorldCover 2021 (ingest/landcover.py), and the month of the latest fire.
"""

from datetime import datetime

import numpy as np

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
