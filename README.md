# Fuel Route API

A Django 6.1 API. Give it a start and a finish anywhere in the USA and it returns:

- the driving route (GeoJSON, plus a link to an interactive map),
- the fuel stops that make the trip cheapest, for a truck with a **500-mile range** at **10 MPG**,
- how many gallons to buy at each stop, and the **total fuel cost**.

```
GET /api/route/?start=Chicago, IL&finish=Denver, CO
```

**One external call per request**: a single routing request. A coast-to-coast trip (NY → LA,
2,800 mi, ~390 candidate stations) is planned in about 25–100 ms after the route comes back,
and a repeated query is answered from cache in ~10 ms with no external calls. Every response
reports `meta.external_calls`, so this is checkable from Postman.

## Design decisions

- **Stations are geocoded offline, once.** The CSV has no coordinates. Geocoding 8k rows through
  a free API would blow the call budget, so `import_stations` matches each row's city/state to
  the US Census gazetteer (6,420 US stations; Canadian rows dropped, duplicate IDs merged).
- **One routing call per request.** "City, ST" and "lat,lon" inputs resolve locally; only
  free-form street addresses need a geocoder. Routes and whole plans are cached.
- **A real optimizer, not a heuristic.** Dynamic programming over (station, fuel left) gives the
  cheapest bill, verified against brute force. Ties go to the plan with fewer stops.
  `stop_penalty` optionally trades a little money for fewer stops.
- **Stated assumptions.** The truck starts empty and fills at the cheapest station within
  30 miles of the start. Stations sit at their town's centre (the CSV has no coordinates),
  so the search allows 10 miles from the route.
- **Scaling.** The cache is in-process (one worker). For more workers, point `CACHES` at Redis;
  the station index is ~7k rows in numpy and loads at boot.

## Quick start

```bash
uv sync                                   # or: pip install django requests numpy python-dotenv
cp .env.example .env                      # set DJANGO_SECRET_KEY (or DJANGO_DEBUG=1), optional ORS key
uv run python manage.py migrate
uv run python manage.py import_stations   # ~0.3 s, offline
uv run python manage.py runserver
```

- API: `http://127.0.0.1:8000/api/route/?start=New York, NY&finish=Los Angeles, CA`
- Map: `http://127.0.0.1:8000/map/?start=New York, NY&finish=Los Angeles, CA`
- Postman: import `postman/fuel-route-api.postman_collection.json`
- Tests: `uv run python manage.py test fuel`

## API

`GET /api/route/?start=…&finish=…` or `POST /api/route/` with `{"start": "…", "finish": "…"}`

| Param | Accepts |
|---|---|
| `start`, `finish` | `"City, ST"` (resolved offline), `"lat,lon"`, or a street address (one geocoding call) |
| `stop_penalty` | optional, USD per stop, default `0` (strictly cheapest bill). See below |

Response (trimmed):

```json
{
  "summary": { "distance_mi": 1002.7, "duration_h": 17.76, "fuel_stops": 3,
               "total_gallons": 100.27, "total_fuel_cost": 292.46, "avg_price_per_gallon": 2.917 },
  "fuel_stops": [
    { "stop": 1, "name": "Gulf", "city": "Bensenville", "state": "IL", "price_per_gallon": 3.059,
      "mile_marker": 14.0, "fuel_on_arrival_mi": 0.0, "gallons": 20.24, "cost": 61.92,
      "location": { "lat": 41.95, "lon": -87.94 } }
  ],
  "route": { "provider": "openrouteservice (driving-hgv)", "geometry": { "type": "LineString", "coordinates": [] } },
  "map_url": "http://127.0.0.1:8000/map/?start=Chicago%2C+IL&finish=Denver%2C+CO",
  "assumptions": { "max_range_mi": 500, "mpg": 10, "starts_with": "empty tank, …" },
  "meta": { "stations_considered": 202, "timing_ms": { "routing": 1117.0, "optimization": 61.9 } }
}
```

Errors return `{"error": "…"}` with `400` (bad input or outside the USA), `422` (no road
route, or no station reachable within 500 miles), `429` (rate limit) or `502` (routing
service down).

## How it works

```
start/finish ──► resolve (offline gazetteer) ──► 1 routing call ──► stations near route ──► DP optimizer ──► JSON / map
```

1. **Stations are geocoded once, offline.** The price CSV has no coordinates, and geocoding
   8,000 rows through a free API on each request is out of the question. `import_stations`
   matches each stop's city and state against the US Census 2024 gazetteer
   (`data/us_places.csv`, built by `scripts/build_places.py` from public Census files).
   - Canadian rows are dropped (the route is USA-only).
   - Repeated OPIS IDs are merged, keeping the cheapest price.
   - 6,420 unique US stations are loaded. About 3% of US rows are in tiny unincorporated
     places the gazetteer doesn't list, and are skipped.
2. **Locations.** `"City, ST"` and `lat,lon` inputs are resolved from the same gazetteer, so
   they need no API call. Only free-form street addresses hit a geocoder (Nominatim).
3. **One routing call.** OpenRouteService `driving-hgv` (truck profile, via `api.heigit.org`, the host that replaced `api.openrouteservice.org` in Nov 2026) when `ORS_API_KEY` is
   set, otherwise the public OSRM server. Routes are cached.
4. **Stations near the route.** The route is resampled every 2 miles. Numpy then finds each
   station's nearest route point, within 10 miles (stations sit at their town's centre). That
   point gives the station's mile marker along the route.
5. **Optimizer** (`fuel/services/optimizer.py`). Dynamic programming over (station, fuel left),
   with fuel counted in whole miles of range: 0–500, so 0.1-gallon steps.
   - It minimizes `fuel cost + stop_penalty × stops`.
   - By default (`stop_penalty=0`) it gives the strictly cheapest bill, verified against brute
     force on random routes; among equally cheap plans it picks the one with fewest stops.
   - The cheapest plan for NY → LA is $831.04 with 11 stops, some of them small top-ups that
     save cents. `stop_penalty=5` gives 6 stops for $838.39 (0.9% more), which a driver may
     prefer.
   - The reported total is always the real fuel bill, never the penalty.
   - The DP picks the stops. The exact gallons at each are computed without rounding.

### Performance and caching

| Layer | What is cached | Effect |
|---|---|---|
| Station index | all stations as numpy arrays, loaded once per process | no DB query per request |
| Gazetteer | 49k US places in memory | "City, ST" resolves in microseconds, no API call |
| Route cache | routing response per coordinate pair (24 h) | no repeat call to the routing API |
| Plan cache | the full response per route + stop penalty (1 h) | repeat queries in ~10 ms |
| HTTP | pooled keep-alive session to the routing API; gzip responses | less TLS handshaking; NY → LA payload 300 KB → 75 KB |

The cache is per-process `LocMemCache`. With several workers, point `CACHES` at Redis.

### Security

- **The API key never leaves the server.** It is read from `.env` (gitignored, never committed)
  and sent only in the `Authorization` header, never in a URL. Upstream failures are logged
  server-side by exception type only. Clients get a generic message, because `requests`
  exception text contains the request URL. Tests check both.
- **Secure by default.** `DEBUG` is off unless `DJANGO_DEBUG=1`, and a real `DJANGO_SECRET_KEY`
  is required otherwise. `DJANGO_HTTPS=1` turns on HTTPS redirects and HSTS.
- **Minimal attack surface.** The service is stateless: no admin, auth, sessions or cookies, so
  those apps and middleware are not installed. CSRF has no cookie session to protect, so it is
  not needed and its system check is silenced with that reason.
- **Input validation.**
  - Locations are capped at 200 characters and must be inside the USA. Non-US state codes are
    rejected.
  - `stop_penalty` must be a number from 0 to 1000 (this also rejects NaN).
  - POST bodies must be JSON objects with string fields. Methods are limited to GET and POST.
- **Rate limiting.** 30 requests per minute per client IP (configurable). This protects the
  routing quota.
- **Browser hardening on the map page.**
  - A strict Content-Security-Policy (Django 6 native, nonce-based) allows only our own inline
    code, Leaflet and OSM tiles.
  - Leaflet is pinned with Subresource Integrity.
  - Popups HTML-escape every station field.
  - `X-Frame-Options: DENY`, `nosniff`, and an origin-only referrer policy.
- `pip-audit` reports no known vulnerabilities in the dependencies.

### Assumptions

- The truck starts empty and fills at the cheapest station within 30 miles of the start.
  Every mile of the trip is paid for, so total gallons = distance ÷ 10.
- The tank holds 50 gallons (500 mi ÷ 10 MPG). The truck arrives at the destination close to
  empty.
- Detours to stations are not added to the distance: stations are within 10 miles of the
  route by construction.
- Prices are taken as listed in the provided file.

## Project layout

```
config/                     settings (FUEL constants, cache), urls
fuel/models.py              FuelStation
fuel/management/commands/   import_stations
fuel/services/geo.py        gazetteer lookup, haversine
fuel/services/routing.py    input parsing, address geocoding fallback, the one routing call (+cache)
fuel/services/stations.py   in-memory station index, stations-along-route query
fuel/services/optimizer.py  DP fuel planner
fuel/views.py               /api/route/ and /map/ (Leaflet)
fuel/tests/                 optimizer (incl. brute-force check), API, caching and security tests
```

## Deploying on Railway

Live: https://fuel-api-production-3d3fc00a.up.railway.app (map: [/map/](https://fuel-api-production-3d3fc00a.up.railway.app/map/?start=Chicago,+IL&finish=Denver,+CO)).
The first request after a quiet spell may take a few seconds while the service wakes up.

`railway.json` builds the station table into the image (`migrate` + `import_stations`) and runs
gunicorn with one worker, so every request shares the same in-process cache. Set these service variables:

| Variable | Value |
|---|---|
| `ORS_API_KEY` | your OpenRouteService key |
| `DJANGO_SECRET_KEY` | a fresh random secret |
| `DJANGO_ALLOWED_HOSTS` | `<app>.up.railway.app` |
| `DJANGO_HTTPS` | `1` |
| `DJANGO_CLIENT_IP_HEADER` | `HTTP_X_REAL_IP` (per-client rate limiting behind Railway's proxy) |

The service is linked to this GitHub repo, so every push to `main` redeploys.
