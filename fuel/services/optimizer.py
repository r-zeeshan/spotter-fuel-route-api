"""Cheapest refuelling plan along a fixed route.

Dynamic programming over (station, fuel left on arrival), with fuel measured in whole miles
of range (0..500, i.e. 0.1 gallon steps):

    cost[j][f] = cheapest way to reach station j with f miles of fuel in the tank

At each station you may buy any amount (paying a fixed `stop_penalty` for stopping at all),
then drive to any station within range. The destination is the final node; arriving there
with fuel to spare is never cheaper, so the best plan finishes near empty.

`stop_penalty` (USD) stands in for the time a stop costs a driver. The default 0 gives the
strict minimum fuel bill; a tiny internal tie-break then prefers fewer stops among equally
cheap plans. With a few dollars you avoid plans that top up 1 gallon to save 3 cents.
Everything for one station is vectorised with numpy: ~n numpy operations for n stations.

The DP picks *which* stations to use. The exact gallons at each are then computed without
1-mile rounding by a classic greedy over just those stations (optimal for a fixed set).
"""
from dataclasses import dataclass, field

import numpy as np

from .stations import Candidate

TIE_BREAK_USD = 1e-6  # far below a cent: never changes the bill, only picks fewer stops on ties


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
    """Vehicle starts with an empty tank and fills at a station near the origin.

    The first fill is at the cheapest station within `start_window_mi` of the start (along the
    route). The vehicle is treated as being there at mile 0, so every mile of the trip is paid for.
    """
    first = [c for c in candidates if c.mile <= start_window_mi]
    if not first:
        raise NoFeasiblePlan(f"No fuel station within {start_window_mi:.0f} miles of the start of the route")
    origin = min(first, key=lambda c: c.price)

    # Several stops in one town share a mile marker: keep only the cheapest per mile.
    by_mile: dict[int, Candidate] = {}
    for c in candidates:
        if c.mile > origin.mile:
            m = int(round(c.mile))
            if m not in by_mile or c.price < by_mile[m].price:
                by_mile[m] = c
    stations = [origin] + [by_mile[m] for m in sorted(by_mile) if m < distance_mi]
    miles = np.array([0.0] + [c.mile for c in stations[1:]] + [distance_mi])

    chosen = _choose_stops(miles, np.array([c.price for c in stations]), max_range_mi, mpg,
                           stop_penalty + TIE_BREAK_USD)
    return _fill_plan([stations[i] for i in chosen], [miles[i] for i in chosen], distance_mi, max_range_mi, mpg)


def _choose_stops(miles, prices, max_range_mi, mpg, stop_penalty) -> list[int]:
    """Return indices of the stations to stop at (node n = destination)."""
    n, R = len(prices), int(max_range_mi)
    pos = np.rint(miles).astype(int)
    levels = np.arange(R + 1)
    INF = np.inf

    cost = np.full((n + 1, R + 1), INF)  # cost to arrive at node with f fuel
    cost[0, 0] = 0.0
    parent = np.full((n + 1, R + 1, 2), -1, dtype=np.int64)  # (previous station, fuel when leaving it)
    bought_from = np.full((n, R + 1), -1, dtype=np.int64)  # fuel on arrival before buying up to g

    for i in range(n):
        arrive = cost[i]
        if not np.isfinite(arrive).any():
            continue
        per_mile = prices[i] / mpg
        # Leaving with g: either no purchase (g == arrival fuel), or arrived with f <= g and
        # bought g - f, paying the stop penalty. Use a running minimum of cost[f] - f*price.
        shifted = arrive - levels * per_mile
        run_min = np.minimum.accumulate(shifted)
        run_arg = np.maximum.accumulate(np.where(shifted == run_min, levels, 0))
        buy = run_min + levels * per_mile + stop_penalty
        leave = np.minimum(arrive, buy)
        bought_from[i] = np.where(buy < arrive, run_arg, -1)

        # Drive to every node within range in one vectorised step.
        j_hi = np.searchsorted(pos, pos[i] + R, side="right")
        js = np.arange(i + 1, min(j_hi, n + 1))
        if js.size == 0:
            continue
        d = pos[js] - pos[i]
        padded = np.concatenate([leave, np.full(R + 1, INF)])
        g_idx = d[:, None] + levels[None, :]  # leave with g = d + f, arrive with f
        cand = padded[g_idx]
        better = cand < cost[js]
        cost[js] = np.where(better, cand, cost[js])
        jj, ff = np.nonzero(better)
        parent[js[jj], ff, 0] = i
        parent[js[jj], ff, 1] = g_idx[jj, ff]

    if not np.isfinite(cost[n]).any():
        gap = _largest_gap(pos, R)
        raise NoFeasiblePlan(f"Gap of more than {R} miles without a fuel station after mile {gap}")

    # Walk back from the destination, recording stations where fuel was bought.
    chosen, node, f = [], n, int(np.argmin(cost[n]))
    while node > 0 or f > 0:
        prev, g = parent[node, f]
        if prev < 0:
            break
        if bought_from[prev, g] >= 0:
            chosen.append(int(prev))
            f = int(bought_from[prev, g])
        else:
            f = int(g)
        node = int(prev)
    if 0 not in chosen:
        chosen.append(0)
    return sorted(set(chosen))


def _largest_gap(pos, R) -> int:
    gaps = np.diff(pos)
    k = int(np.argmax(gaps > R))
    return int(pos[k])


def _fill_plan(stations: list[Candidate], miles: list[float], distance_mi: float, max_range_mi: float,
               mpg: float) -> Plan:
    """Exact purchases for a fixed list of stops: if a cheaper chosen stop is within range, buy
    just enough to reach it; otherwise fill up (or buy just enough to finish)."""
    plan, fuel = Plan(), 0.0
    nodes = list(zip(miles, [s.price for s in stations], stations, strict=True)) + [(distance_mi, 0.0, None)]
    for i, (mile, price, cand) in enumerate(nodes[:-1]):
        reach = mile + max_range_mi
        target = None
        for m, p, _ in nodes[i + 1:]:
            if m > reach + 1e-6:
                break
            if p < price:
                target = m
                break
        need = (target - mile) if target is not None else max_range_mi
        next_mile = nodes[i + 1][0]
        need = max(need, next_mile - mile)  # always enough to reach the next chosen stop
        buy = min(max(0.0, need - fuel), max_range_mi - fuel)
        if buy > 1e-6:
            gallons = buy / mpg
            plan.stops.append(Stop(cand, gallons, gallons * price, fuel))
            plan.total_gallons += gallons
            plan.total_cost += gallons * price
        fuel = fuel + buy - (next_mile - mile)
        if fuel < -1e-6:
            raise NoFeasiblePlan(f"Cannot reach mile {next_mile:.0f} from mile {mile:.0f}")
    return plan
