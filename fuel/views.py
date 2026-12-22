import json
import time
from functools import wraps
from urllib.parse import urlencode

from django.conf import settings
from django.core.cache import cache
from django.http import JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods

from .services.optimizer import NoFeasiblePlan, Plan, plan_fuel
from .services.routing import (
    RoutingError,
    external_calls,
    get_route,
    reset_external_calls,
    resolve,
)
from .services.stations import get_index, nearest_station, resample, stations_along

PLAN_TTL = 60 * 60  # prices are static, but keep plans fresh after a re-import


def rate_limited(view):
    """Fixed-window limit per client IP. Each uncached request costs one routing-API call."""

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        ip = request.META.get(settings.CLIENT_IP_HEADER) or request.META.get("REMOTE_ADDR", "")
        key = f"rl:{ip}:{int(time.time() // 60)}"
        if cache.get_or_set(key, 0, 61) >= settings.RATE_LIMIT_PER_MINUTE:
            return JsonResponse({"error": "Too many requests, try again in a minute"}, status=429)
        try:
            cache.incr(key)
        except ValueError:  # evicted between get_or_set and incr
            cache.set(key, 1, 61)
        return view(request, *args, **kwargs)

    return wrapper


def parse_params(src) -> tuple[str, str, float]:
    start, finish = src.get("start", ""), src.get("finish", "")
    if not isinstance(start, str) or not isinstance(finish, str):
        raise RoutingError("start and finish must be strings")
    penalty = src.get("stop_penalty")
    if penalty in (None, ""):
        return start, finish, settings.FUEL["STOP_PENALTY_USD"]
    try:
        penalty = float(penalty)
    except (TypeError, ValueError):
        raise RoutingError("stop_penalty must be a number (USD)") from None
    if not 0 <= penalty <= 1000:  # also rejects NaN
        raise RoutingError("stop_penalty must be between 0 and 1000")
    return start, finish, penalty


def build_plan(start_q: str, finish_q: str, stop_penalty: float) -> dict:
    t0 = time.perf_counter()
    reset_external_calls()
    start, finish = resolve(start_q), resolve(finish_q)
    if (start.lat, start.lon) == (finish.lat, finish.lon):
        raise RoutingError("start and finish are the same place")

    # Whole-plan cache: a repeated query skips routing, station search and optimisation.
    key = f"plan:{start.lat:.5f},{start.lon:.5f}:{finish.lat:.5f},{finish.lon:.5f}:{stop_penalty:g}"
    if (data := cache.get(key)) is not None:
        data["meta"]["cached"] = True
        data["meta"]["external_calls"] = external_calls()
        data["meta"]["timing_ms"] = {"total": round((time.perf_counter() - t0) * 1000, 1)}
        return data

    route = get_route(start, finish)
    t_route = time.perf_counter()

    cfg = settings.FUEL
    candidates = stations_along(route.coords, route.distance_mi, cfg["SEARCH_RADIUS_MI"])
    note = None
    if not candidates and route.distance_mi <= cfg["MAX_RANGE_MI"]:
        # The price file has regions with no stations (e.g. most of California). One tank covers
        # this trip, so no stop is needed: price the fuel at the nearest listed station.
        near = nearest_station(start.lat, start.lon)
        gallons = route.distance_mi / cfg["MPG"]
        plan = Plan(total_gallons=gallons, total_cost=gallons * float(near["price"]))
        note = (f"No listed station on this route, and one tank covers it. Fuel is priced at the nearest "
                f"listed station: {near['name']}, {near['city']}, {near['state']}.")
    else:
        plan = plan_fuel(candidates, route.distance_mi, cfg["MAX_RANGE_MI"], cfg["MPG"],
                         cfg["START_WINDOW_MI"], stop_penalty)
        first_mile = plan.stops[0].candidate.mile
        if first_mile > cfg["START_WINDOW_MI"]:
            note = (f"The first listed station is {first_mile:.0f} miles in. The truck starts with enough fuel "
                    f"to reach it, and that fuel is paid for there.")

    rows = get_index().rows
    stops = []
    for n, s in enumerate(plan.stops, 1):
        r = rows[s.candidate.opis_id]
        stops.append({
            "stop": n,
            "opis_id": r["opis_id"],
            "name": r["name"],
            "address": r["address"],
            "city": r["city"],
            "state": r["state"],
            "location": {"lat": r["lat"], "lon": r["lon"]},
            "price_per_gallon": float(r["price"]),
            "mile_marker": round(s.candidate.mile, 1),
            "distance_from_route_mi": round(s.candidate.offset_mi, 1),
            "fuel_on_arrival_mi": round(s.arrive_fuel_mi, 1),
            "gallons": round(s.gallons, 2),
            "cost": round(s.cost, 2),
        })

    # Thin the geometry for the payload (~every 0.25 mi); the map still looks exact.
    lat, lon, _ = resample(route.coords, 0.25)
    geometry = {"type": "LineString", "coordinates": [[round(x, 5), round(y, 5)] for x, y in zip(lon, lat, strict=True)]}

    data = {
        "start": {"query": start.query, "label": start.label, "lat": start.lat, "lon": start.lon},
        "finish": {"query": finish.query, "label": finish.label, "lat": finish.lat, "lon": finish.lon},
        "summary": {
            "distance_mi": round(route.distance_mi, 1),
            "duration_h": round(route.duration_s / 3600, 2),
            "fuel_stops": len(stops),
            "total_gallons": round(plan.total_gallons, 2),
            "total_fuel_cost": round(plan.total_cost, 2),
            "avg_price_per_gallon": round(plan.total_cost / plan.total_gallons, 3) if plan.total_gallons else None,
        },
        "note": note,
        "assumptions": {
            "max_range_mi": cfg["MAX_RANGE_MI"],
            "mpg": cfg["MPG"],
            "tank_gallons": cfg["MAX_RANGE_MI"] / cfg["MPG"],
            "start": "every mile is paid for; the first fill is at the cheapest station near the start",
            "station_search_radius_mi": cfg["SEARCH_RADIUS_MI"],
            "stop_penalty_usd": stop_penalty,
        },
        "fuel_stops": stops,
        "route": {"provider": route.provider, "geometry": geometry},
        "map_path": reverse("route-map") + "?" + urlencode(
            {"start": start_q, "finish": finish_q, "stop_penalty": f"{stop_penalty:g}"}),
        "meta": {
            "cached": False,
            "external_calls": external_calls(),
            "stations_considered": len(candidates),
            "timing_ms": {
                "routing": round((t_route - t0) * 1000, 1),
                "optimization": round((time.perf_counter() - t_route) * 1000, 1),
            },
        },
    }
    cache.set(key, data, PLAN_TTL)
    return data


def _plan_or_error(src):
    try:
        return build_plan(*parse_params(src)), None
    except RoutingError as exc:
        return None, (str(exc), exc.status)
    except NoFeasiblePlan as exc:
        return None, (str(exc), 422)


@rate_limited
@require_http_methods(["GET", "POST"])
def route_api(request):
    src = request.GET
    if request.method == "POST":
        try:
            src = json.loads(request.body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            src = None
        if not isinstance(src, dict):
            return JsonResponse({"error": 'Body must be a JSON object: {"start": "...", "finish": "..."}'}, status=400)
    data, err = _plan_or_error(src)
    if err:
        return JsonResponse({"error": err[0]}, status=err[1])
    data["map_url"] = request.build_absolute_uri(data.pop("map_path"))
    return JsonResponse(data)


@rate_limited
@require_GET
def route_map(request):
    data, error, status = None, None, 200
    if request.GET.get("start") or request.GET.get("finish"):
        data, err = _plan_or_error(request.GET)
        if err:
            error, status = err
    return render(request, "fuel/map.html", {
        "data": data, "error": error,
        "start": request.GET.get("start", ""), "finish": request.GET.get("finish", ""),
        "stop_penalty": request.GET.get("stop_penalty", ""),
    }, status=status)
