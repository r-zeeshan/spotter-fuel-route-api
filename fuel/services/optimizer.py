"""Cheapest refuelling plan along a fixed route.

With every station on a line, the cheapest plan has a simple exact rule. At each station:
  * if a cheaper station is within range, buy just enough to reach the first such one;
  * otherwise fill up (or buy just enough to finish the trip).
The first rule never buys fuel that could be bought cheaper later. The second buys as much as
useful of the cheapest fuel around. It needs one pass over the stations.

Stops that save nothing (equal prices) are then dropped. The cheapest plan can still include small
top-ups that save cents; `stop_penalty` (USD) optionally drops those too: stops are removed one by
one, least valuable first, while skipping one adds no more than the penalty to the bill.
"""
from dataclasses import dataclass, field

from .stations import Candidate

EPS = 1e-6


class NoFeasiblePlan(Exception):
    pass


@dataclass
class Stop:
    candidate: Candidate
    gallons: float
    cost: float
    arrive_fuel_mi: float


@dataclass
class Plan:
    stops: list[Stop] = field(default_factory=list)
    total_gallons: float = 0.0
    total_cost: float = 0.0


def plan_fuel(candidates: list[Candidate], distance_mi: float, max_range_mi: float, mpg: float,
              start_window_mi: float, stop_penalty: float = 0.0) -> Plan:
    """`candidates` must be sorted by mile.

    The first stop is the cheapest station within `start_window_mi` of the start, or the first
    one on the route if there is none that close. It is treated as being at mile 0, so the fuel
    burned to reach it is bought there too and every mile of the trip is paid for.
    """
    if not candidates:
        raise NoFeasiblePlan("No listed fuel station along this route")
    origin = min([c for c in candidates if c.mile <= start_window_mi] or candidates[:1], key=lambda c: c.price)
    if origin.mile > max_range_mi:
        raise NoFeasiblePlan(f"The first listed fuel station is {origin.mile:.0f} miles into the route, "
                             f"which is beyond the {max_range_mi:.0f}-mile range")
    stations = [(0.0, origin)] + [(c.mile, c) for c in candidates if c.mile > origin.mile]
    plan = _cheapest(stations, distance_mi, max_range_mi, mpg)

    while len(plan.stops) > 1:
        used = {id(s.candidate) for s in plan.stops}
        stations = [s for s in stations if id(s[1]) in used]
        options = []
        for i in range(1, len(stations)):
            try:
                options.append(_cheapest(stations[:i] + stations[i + 1:], distance_mi, max_range_mi, mpg))
            except NoFeasiblePlan:  # this stop is needed to stay within range
                continue
        best = min(options, key=lambda p: p.total_cost, default=None)
        if best is None or best.total_cost - plan.total_cost > stop_penalty + EPS:
            break
        plan = best
    return plan


def _cheapest(stations: list[tuple[float, Candidate]], distance_mi: float, max_range_mi: float, mpg: float) -> Plan:
    plan, fuel = Plan(), 0.0  # fuel is measured in miles of range
    for i, (mile, station) in enumerate(stations):
        ahead = stations[i + 1:]
        next_mile = ahead[0][0] if ahead else distance_mi
        if next_mile - mile > max_range_mi + EPS:
            raise NoFeasiblePlan(
                f"No listed fuel station between mile {mile:.0f} and mile {next_mile:.0f}, "
                f"which is beyond the {max_range_mi:.0f}-mile range")
        target = min(distance_mi, mile + max_range_mi)
        for m, s in ahead:
            if m > target:
                break
            if s.price < station.price:
                target = m
                break
        buy = target - mile - fuel
        if buy > EPS:
            gallons = buy / mpg
            plan.stops.append(Stop(station, gallons, gallons * station.price, fuel))
            plan.total_gallons += gallons
            plan.total_cost += gallons * station.price
            fuel += buy
        fuel -= next_mile - mile
    return plan
