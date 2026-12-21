"""Offline geocoding against the Census gazetteer (data/us_places.csv), plus distance helpers."""
import csv
import re
from functools import lru_cache

import numpy as np
from django.conf import settings

EARTH_RADIUS_MI = 3958.8

US_STATES = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "DC", "FL", "GA", "HI", "ID", "IL", "IN", "IA", "KS",
    "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY", "NC",
    "ND", "OH", "OK", "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY",
}

# Rough bounding box of the 50 states, used to reject coordinates outside the USA.
US_BOUNDS = {"lat": (18.0, 72.0), "lon": (-180.0, -66.0)}


def normalize_city(name: str) -> str:
    """Must match scripts/build_places.py so lookups hit the same keys."""
    name = re.sub(r"\bSaint(e)?\b", "St", name.strip(), flags=re.I)
    name = re.sub(r"\bMc (?=\w)", "Mc", name, flags=re.I)
    name = re.sub(r"\bFort\b", "Ft", name, flags=re.I)
    name = re.sub(r"\bMount\b", "Mt", name, flags=re.I)
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", "", name.lower().replace("-", " "))).strip()


@lru_cache(maxsize=1)
def places() -> dict[tuple[str, str], tuple[float, float]]:
    with open(settings.PLACES_CSV, newline="") as f:
        return {(r["city"], r["state"]): (float(r["lat"]), float(r["lon"])) for r in csv.DictReader(f)}


def lookup_city(city: str, state: str) -> tuple[float, float] | None:
    return places().get((normalize_city(city), state.strip().upper()))


def in_usa(lat: float, lon: float) -> bool:
    return US_BOUNDS["lat"][0] <= lat <= US_BOUNDS["lat"][1] and US_BOUNDS["lon"][0] <= lon <= US_BOUNDS["lon"][1]


def haversine_mi(lat1, lon1, lat2, lon2):
    """Vectorised great-circle distance in miles (numpy arrays or scalars)."""
    lat1, lon1, lat2, lon2 = map(np.radians, (lat1, lon1, lat2, lon2))
    a = np.sin((lat2 - lat1) / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin((lon2 - lon1) / 2) ** 2
    return 2 * EARTH_RADIUS_MI * np.arcsin(np.sqrt(a))
