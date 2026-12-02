"""Forecast weather on a regular grid, with fast interpolation to particle positions."""

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from sim.constants import (
    HPBL_MIN_M,
    LEVEL_HEIGHTS_M,
    M_PER_DEG,
    MIN_LEVEL_HEIGHT_M,
    MODEL_LEVELS,
    STD_LEVEL_HEIGHT_M,
)


def _frac(axis: np.ndarray, x: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Lower index and weight of x on an ascending axis (clamped at both ends)."""
    if len(axis) == 1:
        return np.zeros(x.shape, dtype=np.intp), np.zeros(x.shape)
    step = (axis[-1] - axis[0]) / (len(axis) - 1)
    if np.size(x) > 64 and np.allclose(np.diff(axis), step, rtol=1e-9, atol=0.0):
        # Regular grid: index by arithmetic (several times faster than searchsorted). At an
        # exact grid point rounding may pick the neighbouring cell; the value is the same.
        i = np.clip(np.floor((x - axis[0]) / step).astype(np.intp), 0, len(axis) - 2)
    else:
        i = np.clip(np.searchsorted(axis, x, side="right") - 1, 0, len(axis) - 2)
    w = np.clip((x - axis[i]) / (axis[i + 1] - axis[i]), 0.0, 1.0)
    return i, w


@dataclass
class Met:
    """times: seconds since t0 (ascending). lats, lons ascending.
    u, v: [time, level, lat, lon] m/s for 10 m, then the pressure levels, lowest first
    (925, 850, 700 hPa, or 975, 950, 925, 900, 850, 700 hPa).
    hpbl: [time, lat, lon] m.
    z_agl: optional [time, n pressure levels, lat, lon], true height above ground of the
    pressure levels; without it the fixed `heights` are used everywhere."""

    times: np.ndarray
    lats: np.ndarray
    lons: np.ndarray
    u: np.ndarray
    v: np.ndarray
    hpbl: np.ndarray
    heights: np.ndarray = field(default_factory=lambda: np.array(LEVEL_HEIGHTS_M))
    t0: np.datetime64 | None = None  # absolute time of second 0
    z_agl: np.ndarray | None = None

    def __post_init__(self):
        self._nk = self.u.shape[1]
        self._yx = len(self.lats) * len(self.lons)
        self._div = None  # horizontal divergence, built on first use
        self._slabs: dict[float, tuple] = {}  # fields blended to one time, a few kept

    def _divergence(self) -> np.ndarray:
        """Horizontal wind divergence (1/s) on the grid: how fast air spreads out sideways."""
        if self._div is None:
            cos = np.cos(np.radians(self.lats))[None, None, :, None]
            if len(self.lons) > 1 and len(self.lats) > 1:
                dudx = np.gradient(self.u.astype(float), self.lons, axis=3)
                dvdy = np.gradient(self.v.astype(float) * cos, self.lats, axis=2)
                self._div = ((dudx + dvdy) / (M_PER_DEG * cos)).astype(np.float32)
            else:
                self._div = np.zeros(self.u.shape, dtype=np.float32)
        return self._div

    def inside(self, lon, lat):
        return (
            (lon >= self.lons[0]) & (lon <= self.lons[-1])
            & (lat >= self.lats[0]) & (lat <= self.lats[-1])
        )  # fmt: skip

    def _slab(self, t: float) -> tuple:
        """All fields blended linearly to time t, over the whole grid (small: one time step).
        Doing the time blend once per step, not once per particle, halves the lookups.
        Laid out so one lookup gives everything a particle needs at a grid corner:
          pair [yx*level, 3 (u, v, divergence), 2 (this level, the one above)]
          z    [yx, pressure level] height above ground, or None
          h    [yx] boundary-layer height"""
        t = float(t)
        if t in self._slabs:
            return self._slabs[t]
        ti, tw = _frac(self.times, np.array([t]))
        i0, w1 = int(ti[0]), float(tw[0])
        i1 = min(i0 + 1, len(self.times) - 1)

        def blend(f):  # [time, (level,) lat, lon] -> [lat*lon, (level)]
            a = f[i0].astype(float)
            a = a if w1 == 0.0 else (1.0 - w1) * a + w1 * f[i1]
            return a.reshape(a.shape[0], -1).T if a.ndim == 3 else a.ravel()

        uvd = np.stack([blend(self.u), blend(self.v), blend(self._divergence())], axis=-1)
        pair = sliding_window_view(uvd.reshape(-1, 3), 2, axis=0)
        z = None if self.z_agl is None else np.ascontiguousarray(blend(self.z_agl))
        out = (pair, z, blend(self.hpbl))
        if len(self._slabs) >= 4:  # a step asks for t and t + dt; keep only recent times
            self._slabs.pop(next(iter(self._slabs)))
        self._slabs[t] = out
        return out

    def _corners(self, lon, lat):
        """The 4 (lat, lon) corners around each point: (y*X+x, weight)."""
        nx = len(self.lons)
        yi, yw = _frac(self.lats, lat)
        xi, xw = _frac(self.lons, lon)
        return [((yi + dy) * nx + xi + dx, wy * wx)
                for dy, wy in ((0, 1 - yw), (1, yw))
                for dx, wx in ((0, 1 - xw), (1, xw))]  # fmt: skip

    def pbl(self, t: float, lon, lat):
        """Boundary-layer height (m) at time t (s) and positions, floored at HPBL_MIN_M."""
        h = self._slab(t)[2]
        out = 0.0
        for yx, w in self._corners(lon, lat):
            out = out + w * h[yx]
        return np.maximum(out, HPBL_MIN_M)

    def wind(self, t: float, lon, lat, z, with_divergence: bool = False):
        """u, v (m/s) at time t (s), positions and heights z (m above ground).
        With with_divergence, also the horizontal divergence (1/s) at the same points."""
        pair, zf, _ = self._slab(t)
        corners = self._corners(lon, lat)
        nk = self._nk
        if zf is None:
            zi, zw = _frac(self.heights, z)
        else:  # local height of each pressure level, then the bracket around z
            lev = sum(w[:, None] * zf[yx] for yx, w in corners)  # [point, pressure level]
            hts = np.concatenate([np.full((len(z), 1), self.heights[0]), lev], axis=1)
            zi = (z[:, None] >= lev[:, : nk - 2]).sum(axis=1)  # 0 .. nk-2
            lower = np.take_along_axis(hts, zi[:, None], axis=1)[:, 0]
            upper = np.take_along_axis(hts, zi[:, None] + 1, axis=1)[:, 0]
            zw = np.clip((z - lower) / np.maximum(upper - lower, 1.0), 0.0, 1.0)
        acc = 0.0
        for yx, w in corners:  # zi <= nk-2, so the level above is in the same column
            blk = pair[yx * nk + zi]  # [point, 3, 2]
            acc = acc + blk[..., 0] * (w * (1 - zw))[:, None] + blk[..., 1] * (w * zw)[:, None]
        u, v = acc[:, 0], acc[:, 1]
        return (u, v, acc[:, 2]) if with_divergence else (u, v)


def from_netcdf(paths: list[Path], t0: np.datetime64 | None = None) -> Met:
    """Build a Met from GFS subset files written by weather/gfs.py.

    paths: newest cycle LAST. Older cycles only fill the hours before the next cycle starts
    (each hour uses the newest forecast that had been issued for it by then).
    """
    import xarray as xr

    parts, start_next = [], None
    for path in reversed(paths):
        ds = xr.open_dataset(path).load()
        if start_next is not None:
            ds = ds.sel(valid_time=ds.valid_time < start_next)
        if ds.sizes["valid_time"]:
            # Keep only the levels the model uses, so files with 3 or 6 levels can be joined.
            # A file missing one of them is refused: concat would fill NaN winds silently.
            missing = set(MODEL_LEVELS) - {int(x) for x in ds.isobaricInhPa.values}
            if missing:
                raise ValueError(f"GFS file lacks wind levels {sorted(missing)}: {path.name}")
            parts.append(ds.sel(isobaricInhPa=[float(x) for x in MODEL_LEVELS]))
            start_next = ds.valid_time.values[0]
    ds = xr.concat(parts[::-1], dim="valid_time") if len(parts) > 1 else parts[0]
    ds = ds.sortby("latitude").sortby("longitude").sortby("isobaricInhPa", ascending=False)
    ds = ds.sel(isobaricInhPa=[float(p) for p in MODEL_LEVELS])  # files may hold more levels
    levels = [int(x) for x in ds.isobaricInhPa.values]
    assert levels in ([925, 850, 700], [975, 950, 925, 900, 850, 700]), levels
    if t0 is None:
        t0 = np.datetime64(xr.open_dataset(paths[-1]).valid_time.values[0], "s")
    times = (ds.valid_time.values.astype("datetime64[s]") - t0).astype(float)
    order = ("valid_time", "isobaricInhPa", "latitude", "longitude")
    u = np.concatenate([ds.u10.values[:, None], ds.u.transpose(*order).values], axis=1)
    v = np.concatenate([ds.v10.values[:, None], ds.v.transpose(*order).values], axis=1)
    z_agl = None
    if "gh" in ds and "orog" in ds:
        above = ds.gh.transpose(*order).values - ds.orog.values[:, None]
        # A pressure level under the terrain has no real wind (the model fills in a guess).
        # Use the 10 m wind there, so mountains do not inject made-up flow.
        under = above < 10.0
        u[:, 1:] = np.where(under, u[:, :1], u[:, 1:])
        v[:, 1:] = np.where(under, v[:, :1], v[:, 1:])
        floor = np.array([MIN_LEVEL_HEIGHT_M[p] for p in levels])
        z_agl = np.maximum(above, floor[None, :, None, None])
        z_agl = np.ascontiguousarray(z_agl, dtype=np.float32)
    return Met(
        times=times, lats=ds.latitude.values.astype(float), lons=ds.longitude.values.astype(float),
        u=np.ascontiguousarray(u, dtype=np.float32), v=np.ascontiguousarray(v, dtype=np.float32),
        hpbl=np.ascontiguousarray(ds.hpbl.values, dtype=np.float32), t0=t0, z_agl=z_agl,
        heights=np.array([LEVEL_HEIGHTS_M[0], *(STD_LEVEL_HEIGHT_M[p] for p in levels)]),
    )  # fmt: skip
