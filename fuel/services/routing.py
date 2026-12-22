"""Turn the user's start/finish into coordinates, then get one driving route.

External calls per request:
  * 1 routing call (OpenRouteService truck profile if ORS_API_KEY is set, else public OSRM).
    A second call is made only if OpenRouteService is down: OSRM then serves as the backup.
  * 0 geocoding calls for "City, ST" or "lat,lon" inputs (resolved from the local gazetteer).
  * Only free-form street addresses need a geocoding call (Nominatim, at most 1 per location).
Routes and geocodes are cached, so repeating a query makes no external calls at all.

Upstream errors are logged server-side and never echoed to the client: exception text from
`requests` contains the request URL, and upstream messages are not ours to forward.
"""
import hashlib
import logging
import re
import threading
from dataclasses import dataclass

import requests
from django.conf import settings
from django.core.cache import cache

from .geo import STATE_CODES, US_STATES, in_usa, lookup_city

log = logging.getLogger(__name__)

TIMEOUT = (5, 12)  # connect, read
SNAP_RADIUS_M = 10_000  # city centres can be off the truck network (parks, harbours); ORS defaults to 350 m
ORS_USA = 214  # OpenRouteService country id
MAX_QUERY_LEN = 200
METERS_PER_MILE = 1609.344
LATLON_RE = re.compile(r"^\s*(-?\d{1,3}(?:\.\d+)?)\s*,\s*(-?\d{1,3}(?:\.\d+)?)\s*$")
CITY_STATE_RE = re.compile(r"^\s*([^,]+?)\s*,\s*([A-Za-z]{2}|" + "|".join(STATE_CODES) + r")\s*(?:,\s*(?:USA?|United States))?\s*$", re.I)

# One pooled session: keeps the TLS connection to the routing API alive between requests.
_http = requests.Session()
_http.headers["User-Agent"] = "fuel-route-api/1.0"

# Per-request count of calls to third-party APIs, reported in the response's meta.
_calls = threading.local()


def reset_external_calls() -> None:
    _calls.n = 0


def external_calls() -> int:
    return getattr(_calls, "n", 0)


def _count_call() -> None:
    _calls.n = external_calls() + 1


class RoutingError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Location:
    query: str
    lat: float
    lon: float
    label: str


@dataclass(frozen=True)
class Route:
    coords: list[tuple[float, float]]  # (lon, lat), GeoJSON order
    distance_mi: float
    duration_s: float
    provider: str


def resolve(query: str) -> Location:
    query = (query or "").strip()
    if not query:
        raise RoutingError("start and finish are required")
    if len(query) > MAX_QUERY_LEN:
        raise RoutingError(f"Locations must be at most {MAX_QUERY_LEN} characters")

    if m := LATLON_RE.match(query):
        lat, lon = float(m[1]), float(m[2])
        label = f"{lat:.5f}, {lon:.5f}"
    elif m := CITY_STATE_RE.match(query):
        state = STATE_CODES.get(m[2].upper(), m[2].upper())
        if state not in US_STATES:
            raise RoutingError(f"'{query}' is not a US location ({state} is not a US state code)")
        if hit := lookup_city(m[1], state):
            lat, lon = hit
            label = f"{m[1].strip().title()}, {state}"
        else:
            lat, lon, label = _geocode_remote(query)
    else:
        lat, lon, label = _geocode_remote(query)

    if not in_usa(lat, lon):
        raise RoutingError(f"'{query}' is not inside the USA")
    return Location(query, lat, lon, label)


def _geocode_remote(query: str) -> tuple[float, float, str]:
    key = "geo:" + hashlib.sha256(query.lower().encode()).hexdigest()
    if hit := cache.get(key):
        return hit
    _count_call()
    try:
        r = _http.get(
            "https://nominatim.openstreetmap.org/search",
            params={"q": query, "countrycodes": "us", "format": "json", "limit": 1},
            timeout=TIMEOUT,
        )
        r.raise_for_status()
        data = r.json()
    except (requests.RequestException, ValueError) as exc:
        log.warning("geocoding failed: %s", type(exc).__name__)
        raise RoutingError("Geocoding service unavailable, try again shortly", status=502) from None
    if not data:
        raise RoutingError(f"Could not find '{query}'")
    result = (float(data[0]["lat"]), float(data[0]["lon"]), data[0]["display_name"])
    cache.set(key, result, 60 * 60 * 24 * 30)
    return result


def get_route(start: Location, finish: Location) -> Route:
    key = f"route:{start.lat:.5f},{start.lon:.5f}:{finish.lat:.5f},{finish.lon:.5f}"
    if hit := cache.get(key):
        return hit
    for provider in (_ors, _osrm) if settings.ORS_API_KEY else (_osrm,):
        _count_call()
        try:
            route = provider(start, finish)
        except (requests.RequestException, ValueError, KeyError, IndexError) as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            log.warning("routing failed: %s %s (HTTP %s)", provider.__name__, type(exc).__name__, status)
            continue
        cache.set(key, route)
        return route
    raise RoutingError("Routing service unavailable, try again shortly", status=502)


NO_ROUTE = "No drivable route found between these locations"


def _ors(start: Location, finish: Location) -> Route:
    r = _http.post(
        f"{settings.ORS_BASE_URL}/v2/directions/driving-hgv/geojson",
        json={
            "coordinates": [[start.lon, start.lat], [finish.lon, finish.lat]],
            "radiuses": [SNAP_RADIUS_M, SNAP_RADIUS_M],
            "instructions": False,
            "extra_info": ["countryinfo"],
        },
        headers={"Authorization": settings.ORS_API_KEY},
        timeout=TIMEOUT,
    )
    if r.status_code in (400, 404):  # unroutable points (e.g. Hawaii) or over the distance limit
        raise RoutingError(NO_ROUTE, 422)
    r.raise_for_status()
    feat = r.json()["features"][0]
    # Each entry is [first point, last point, country id]. The route may cross Canada
    # (Detroit to Buffalo does), but both ends must be in the USA.
    countries = feat["properties"]["extras"]["countryinfo"]["values"]
    for loc, (*_, country) in ((start, countries[0]), (finish, countries[-1])):
        if country != ORS_USA:
            raise RoutingError(f"'{loc.query}' is not inside the USA")
    summary = feat["properties"]["summary"]
    return Route(
        coords=feat["geometry"]["coordinates"],
        distance_mi=summary["distance"] / METERS_PER_MILE,
        duration_s=summary["duration"],
        provider="openrouteservice (driving-hgv)",
    )


def _osrm(start: Location, finish: Location) -> Route:
    r = _http.get(
        f"https://router.project-osrm.org/route/v1/driving/{start.lon},{start.lat};{finish.lon},{finish.lat}",
        params={"overview": "full", "geometries": "geojson"},
        timeout=TIMEOUT,
    )
    data = r.json()
    if data.get("code") != "Ok":
        raise RoutingError(NO_ROUTE, 422)
    route = data["routes"][0]
    return Route(
        coords=route["geometry"]["coordinates"],
        distance_mi=route["distance"] / METERS_PER_MILE,
        duration_s=route["duration"],
        provider="osrm (public demo server)",
    )
