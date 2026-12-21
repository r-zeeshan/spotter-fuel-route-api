import itertools
import random

from django.test import SimpleTestCase

from fuel.services.optimizer import NoFeasiblePlan, plan_fuel
from fuel.services.stations import Candidate

R, MPG = 500, 10


def st(mile, price, i=None):
    return Candidate(opis_id=i if i is not None else int(mile * 10), mile=mile, offset_mi=0.0, price=price)


def brute_force_cost(cands, distance):
    """Cheapest bill over every subset of stops (exact purchases via the fixed-set greedy)."""
    from fuel.services.optimizer import _fill_plan

    origin = min((c for c in cands if c.mile <= 30), key=lambda c: c.price)
    rest = [c for c in cands if c.mile > origin.mile]
    best = float("inf")
    for k in range(len(rest) + 1):
        for subset in itertools.combinations(rest, k):
            stops = [origin, *subset]
            miles = [0.0] + [c.mile for c in subset]
            if any(b - a > R for a, b in zip(miles, miles[1:] + [distance], strict=True)):
                continue
            best = min(best, _fill_plan(stops, miles, distance, R, MPG).total_cost)
    return best


class OptimizerTests(SimpleTestCase):
    def test_short_trip_single_stop_buys_only_what_is_needed(self):
        plan = plan_fuel([st(5, 3.00)], 200, R, MPG, 30)
        self.assertEqual(len(plan.stops), 1)
        self.assertAlmostEqual(plan.total_gallons, 20.0)
        self.assertAlmostEqual(plan.total_cost, 60.0)

    def test_total_gallons_always_cover_the_whole_distance(self):
        cands = [st(0, 3.5)] + [st(m, 3.0 + (m % 7) / 10) for m in range(120, 2400, 130)]
        plan = plan_fuel(cands, 2500, R, MPG, 30, stop_penalty=5)
        self.assertAlmostEqual(plan.total_gallons, 250.0, places=6)

    def test_buys_just_enough_to_reach_much_cheaper_station(self):
        # Expensive at the start, cheap at mile 300: buy only 30 gal first.
        plan = plan_fuel([st(0, 4.00), st(300, 2.50)], 700, R, MPG, 30)
        self.assertAlmostEqual(plan.stops[0].gallons, 30.0)
        self.assertAlmostEqual(plan.stops[1].gallons, 40.0)
        self.assertAlmostEqual(plan.total_cost, 30 * 4 + 40 * 2.5)

    def test_fills_up_at_cheap_station_before_expensive_stretch(self):
        plan = plan_fuel([st(0, 2.50), st(400, 4.00), st(800, 4.00)], 900, R, MPG, 30)
        self.assertAlmostEqual(plan.stops[0].gallons, 50.0)  # full tank at the cheap one
        self.assertAlmostEqual(plan.total_cost, 50 * 2.5 + 40 * 4.0)

    def test_matches_brute_force_with_zero_penalty(self):
        rng = random.Random(7)
        for _ in range(25):
            distance = rng.randint(600, 1400)
            cands = [st(rng.uniform(0, 25), round(rng.uniform(2.8, 3.6), 3), 0)]
            cands += [st(m, round(rng.uniform(2.8, 3.6), 3), n + 1)
                      for n, m in enumerate(sorted(rng.sample(range(40, distance), 9)))]
            try:
                plan = plan_fuel(cands, distance, R, MPG, 30, stop_penalty=0)
            except NoFeasiblePlan:
                continue
            # The DP works on whole miles, so allow a few cents of rounding.
            self.assertAlmostEqual(plan.total_cost, brute_force_cost(cands, distance), delta=0.5)

    def test_stop_penalty_reduces_tiny_top_ups(self):
        cands = [st(0, 3.10)] + [st(m, 3.10 - m / 100000) for m in range(20, 1500, 20)]
        cheap = plan_fuel(cands, 1500, R, MPG, 30, stop_penalty=0)
        fewer = plan_fuel(cands, 1500, R, MPG, 30, stop_penalty=5)
        self.assertLess(len(fewer.stops), len(cheap.stops))
        self.assertLessEqual(len(fewer.stops), 4)
        self.assertLessEqual(cheap.total_cost, fewer.total_cost + 1e-9)

    def test_gap_longer_than_range_is_reported(self):
        with self.assertRaisesRegex(NoFeasiblePlan, "Gap"):
            plan_fuel([st(0, 3.0), st(600, 3.0)], 900, R, MPG, 30)

    def test_no_station_near_start(self):
        with self.assertRaisesRegex(NoFeasiblePlan, "start"):
            plan_fuel([st(100, 3.0)], 300, R, MPG, 30)

    def test_equal_cost_prefers_fewer_stops(self):
        # Same price everywhere: every feasible plan costs the same, so take the fewest stops.
        cands = [st(m, 3.00) for m in (5, 100, 200, 300, 400, 495, 600, 700, 800, 900)]
        plan = plan_fuel(cands, 990, R, MPG, 30)
        self.assertEqual(len(plan.stops), 2)
        self.assertAlmostEqual(plan.total_cost, 99.0 * 3.00)
