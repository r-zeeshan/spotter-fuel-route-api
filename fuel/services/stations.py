"""In-memory index of fuel stations and the 'which stations are on this route' query."""
import threading
from dataclasses import dataclass

import numpy as np

from fuel.models import FuelStation

from .geo import EARTH_RADIUS_MI, haversine_mi

_lock = threading.Lock()
_index = None


@dataclass
class StationIndex:
    ids: np.ndarray
    lat: np.ndarray
    lon: np.ndarray
    price: np.ndarray
    rows: dict  # opis_id -> dict with display fields


def get_index() -> StationIndex:
    """Load all stations from the DB once per process (~7k rows, a few ms afterwards)."""
    global _index
    if _index is None:
        with _lock:
            if _index is None:
                rows = list(FuelStation.objects.values("opis_id", "name", "address", "city", "state", "price", "lat", "lon"))
                _index = StationIndex(
                    ids=np.array([r["opis_id"] for r in rows], dtype=np.int64),
                    lat=np.array([r["lat"] for r in rows]),
                    lon=np.array([r["lon"] for r in rows]),
                    price=np.array([float(r["price"]) for r in rows]),
                    rows={r["opis_id"]: r for r in rows},
                )
    return _index


def reset_index():
    global _index
    _index = None


def nearest_station(lat: float, lon: float) -> dict:
    idx = get_index()
    return idx.rows[int(idx.ids[haversine_mi(lat, lon, idx.lat, idx.lon).argmin()])]


def resample(coords: list[tuple[float, float]], step_mi: float):
    """Points along the polyline roughly every `step_mi`, with their cumulative mile marker."""
    pts = np.asarray(coords, dtype=float)
    lon, lat = pts[:, 0], pts[:, 1]
    seg = haversine_mi(lat[:-1], lon[:-1], lat[1:], lon[1:])
    cum = np.concatenate([[0.0], np.cumsum(seg)])
    marks = np.arange(0.0, cum[-1], step_mi)
    marks = np.append(marks, cum[-1])
    return np.interp(marks, cum, lat), np.interp(marks, cum, lon), marks


@dataclass
class Candidate:
    opis_id: int
    mile: float
    offset_mi: float
    price: float


def stations_along(coords, total_miles: float, radius_mi: float, step_mi: float = 2.0) -> list[Candidate]:
    """Stations within `radius_mi` of the route, each tagged with its position along the route."""
    idx = get_index()
    if len(idx.ids) == 0:
        return []
    rlat, rlon, marks = resample(coords, step_mi)
    if marks[-1] > 0:
        marks = marks * (total_miles / marks[-1])  # align to the provider's road distance

    # Cheap bounding-box filter before any trig.
    pad_lat = radius_mi / 69.0
    pad_lon = radius_mi / (69.0 * max(np.cos(np.radians(max(abs(rlat).max(), 1e-6))), 0.2))
    box = (
        (idx.lat >= rlat.min() - pad_lat) & (idx.lat <= rlat.max() + pad_lat)
        & (idx.lon >= rlon.min() - pad_lon) & (idx.lon <= rlon.max() + pad_lon)
    )
    cand = np.nonzero(box)[0]
    if cand.size == 0:
        return []

    # Equirectangular projection (accurate to <1% at these distances) -> squared distances.
    cos0 = np.cos(np.radians(rlat.mean()))
    k = np.radians(1) * EARTH_RADIUS_MI
    rx, ry = rlon * cos0 * k, rlat * k
    sx, sy = idx.lon[cand] * cos0 * k, idx.lat[cand] * k

    best_d = np.full(cand.size, np.inf)
    best_i = np.zeros(cand.size, dtype=np.int64)
    for start in range(0, rx.size, 512):  # chunk to bound memory
        dx = sx[:, None] - rx[None, start:start + 512]
        dy = sy[:, None] - ry[None, start:start + 512]
        d = dx * dx + dy * dy
        j = d.argmin(axis=1)
        dj = d[np.arange(cand.size), j]
        better = dj < best_d
        best_d[better], best_i[better] = dj[better], j[better] + start

    near = np.sqrt(best_d) <= radius_mi
    out = [
        Candidate(int(idx.ids[c]), float(marks[i]), float(np.sqrt(dd)), float(idx.price[c]))
        for c, i, dd in zip(cand[near], best_i[near], best_d[near], strict=True)
    ]
    out.sort(key=lambda c: (c.mile, c.price))
    return out
