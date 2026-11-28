"""Land cover for fire labels: ESA WorldCover 10 m 2021 v200 (CC BY 4.0).

Credit: "ESA WorldCover project 2021 / Contains modified Copernicus Sentinel data (2021)
processed by ESA WorldCover consortium" (Zanaga et al. 2022, doi:10.5281/zenodo.7254221).
Read from the AWS open-data bucket (no account) at the file's built-in 40 m overview, then
reduced to class shares on a 0.004 degree grid (about 400 m, one VIIRS fire pixel), so only a
small file is kept (the 10 m tiles for the domain would be several GB).

    uv run python -m ingest.landcover
"""

import sys

import numpy as np

from ingest import config

CELL_DEG = 0.004
OVERVIEW = 4  # read every 4th 10 m pixel: the tile's built-in 40 m overview
TILE_DEG = 3
URL = "/vsis3/esa-worldcover/v200/2021/map/ESA_WorldCover_10m_2021_v200_{tile}_Map.tif"
PATH = config.DATA_DIR / "landcover" / "worldcover_2021_v200_0p004.npz"
# WorldCover classes -> the groups the labels need
GROUPS = {"crop": (40,), "wild": (10, 20, 30), "built": (50,)}  # tree, shrub, grass


def _grid_shape() -> tuple[int, int]:
    return (round((config.NORTH - config.SOUTH) / CELL_DEG),
            round((config.EAST - config.WEST) / CELL_DEG))  # fmt: skip


def _tiles():
    lat0 = int(np.floor(config.SOUTH / TILE_DEG)) * TILE_DEG
    lon0 = int(np.floor(config.WEST / TILE_DEG)) * TILE_DEG
    for lat in range(lat0, int(config.NORTH), TILE_DEG):
        for lon in range(lon0, int(config.EAST), TILE_DEG):
            yield lat, lon, f"{'N' if lat >= 0 else 'S'}{abs(lat):02d}E{lon:03d}"


def build() -> str:
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.windows import from_bounds

    ny, nx = _grid_shape()
    k = round(CELL_DEG * 3000)  # 40 m overview pixels (1/3000 degree) per grid cell
    shares = {g: np.zeros((ny, nx), np.uint8) for g in GROUPS}
    seen = np.zeros((ny, nx), bool)
    env = {"AWS_NO_SIGN_REQUEST": "YES", "AWS_REGION": "eu-central-1",
           "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR"}  # fmt: skip
    with rasterio.Env(**env):
        for lat, lon, tile in _tiles():
            w, s = max(lon, config.WEST), max(lat, config.SOUTH)
            e, n = min(lon + TILE_DEG, config.EAST), min(lat + TILE_DEG, config.NORTH)
            if e <= w or n <= s:
                continue
            with rasterio.open(URL.format(tile=tile)) as r:
                win = from_bounds(w, s, e, n, r.transform).round_offsets().round_lengths()
                h, wd = round((n - s) / CELL_DEG) * k, round((e - w) / CELL_DEG) * k
                a = r.read(1, window=win, out_shape=(h, wd), resampling=Resampling.nearest)
            i0 = round((config.NORTH - n) / CELL_DEG)  # grid row 0 is the north edge
            j0 = round((w - config.WEST) / CELL_DEG)
            blocks = a.reshape(h // k, k, wd // k, k)
            valid = (blocks > 0).sum(axis=(1, 3))
            for g, classes in GROUPS.items():
                frac = np.isin(blocks, classes).sum(axis=(1, 3)) / np.maximum(valid, 1)
                shares[g][i0:i0 + h // k, j0:j0 + wd // k] = np.round(frac * 100)
            seen[i0:i0 + h // k, j0:j0 + wd // k] |= valid > 0
            print(f"  {tile}: {a.shape} read", flush=True)
    PATH.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(PATH, seen=seen, west=config.WEST, north=config.NORTH, cell=CELL_DEG,
                        **shares)  # fmt: skip
    return f"{PATH.name}: {ny} x {nx} cells, {seen.mean():.0%} covered"


class LandCover:
    """Percent crop / wild (tree, shrub, grass) / built per ~400 m cell."""

    def __init__(self, path=None):
        z = np.load(PATH if path is None else path)
        self.west, self.north, self.cell = float(z["west"]), float(z["north"]), float(z["cell"])
        self.seen = z["seen"]
        self.share = {g: z[g] for g in GROUPS}

    def at(self, lon, lat) -> dict[str, np.ndarray]:
        lon, lat = np.asarray(lon, float), np.asarray(lat, float)
        i = np.floor((self.north - lat) / self.cell).astype(int)
        j = np.floor((lon - self.west) / self.cell).astype(int)
        ok = (i >= 0) & (i < self.seen.shape[0]) & (j >= 0) & (j < self.seen.shape[1])
        i, j = np.clip(i, 0, self.seen.shape[0] - 1), np.clip(j, 0, self.seen.shape[1] - 1)
        ok &= self.seen[i, j]
        out = {g: np.where(ok, s[i, j] / 100.0, np.nan) for g, s in self.share.items()}
        return out


if __name__ == "__main__":
    print(build())
    sys.exit(0)
