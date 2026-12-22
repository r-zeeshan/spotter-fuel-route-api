from decimal import Decimal
from unittest import mock

import requests
from django.core.cache import cache
from django.test import TestCase, override_settings

from fuel.models import FuelStation
from fuel.services import routing
from fuel.services import stations as station_service
from fuel.services.routing import Route, RoutingError, get_route, resolve


def straight_route(a, b, n=200):
    """A fake road: a straight line from a to b, (lon, lat) order."""
    return [(a[1] + (b[1] - a[1]) * k / n, a[0] + (b[0] - a[0]) * k / n) for k in range(n + 1)]


class ResolveTests(TestCase):
    def test_city_state_resolves_offline(self):
        with mock.patch("fuel.services.routing.requests") as req:
            loc = resolve("Chicago, IL")
        req.get.assert_not_called()
        self.assertAlmostEqual(loc.lat, 41.84, places=1)
        self.assertEqual(resolve("Chicago, Illinois").label, loc.label)

    def test_lat_lon(self):
        loc = resolve("40.7128, -74.0060")
        self.assertEqual((loc.lat, loc.lon), (40.7128, -74.006))

    def test_rejects_non_us(self):
        with self.assertRaises(RoutingError):
            resolve("Toronto, ON")
        with self.assertRaises(RoutingError):
            resolve("51.5, -0.12")  # London


class RouteApiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        # Stations along a straight line Chicago -> Denver (~920 mi as the crow flies).
        rows = [
            (1, "START STOP", 41.85, -87.70, "3.20"),
            (2, "IOWA CHEAP", 41.111, -93.702, "2.80"),
            (3, "NEBRASKA", 40.488, -98.859, "3.10"),
            (4, "FAR AWAY", 30.00, -90.00, "1.00"),  # not on the route: must be ignored
        ]
        for i, name, lat, lon, price in rows:
            FuelStation.objects.create(opis_id=i, name=name, address="I-80", city="X", state="IL",
                                       price=Decimal(price), lat=lat, lon=lon)

    def setUp(self):
        cache.clear()
        station_service.reset_index()
        chicago, denver = (41.837, -87.685), (39.762, -104.876)
        self.route = Route(coords=straight_route(chicago, denver), distance_mi=1000.0,
                           duration_s=15 * 3600, provider="fake")
        patcher = mock.patch("fuel.views.get_route", return_value=self.route)
        self.get_route = patcher.start()
        self.addCleanup(patcher.stop)

    def test_plan_shape_and_totals(self):
        r = self.client.get("/api/route/", {"start": "Chicago, IL", "finish": "Denver, CO"})
        self.assertEqual(r.status_code, 200, r.content)
        d = r.json()
        self.assertEqual(self.get_route.call_count, 1)  # one routing call per request
        self.assertAlmostEqual(d["summary"]["total_gallons"], 100.0, places=1)
        names = [s["name"] for s in d["fuel_stops"]]
        self.assertNotIn("FAR AWAY", names)
        self.assertIn("IOWA CHEAP", names)
        self.assertAlmostEqual(sum(s["cost"] for s in d["fuel_stops"]), d["summary"]["total_fuel_cost"], delta=0.05)
        self.assertEqual(d["route"]["geometry"]["type"], "LineString")
        self.assertIn("/map/?", d["map_url"])

    def test_region_without_listed_stations_still_gets_a_cost(self):
        FuelStation.objects.exclude(name="FAR AWAY").delete()
        self.route = Route(self.route.coords, 300.0, 5 * 3600, "fake")
        self.get_route.return_value = self.route
        d = self.client.get("/api/route/", {"start": "Chicago, IL", "finish": "Denver, CO"}).json()
        self.assertEqual(d["fuel_stops"], [])
        self.assertAlmostEqual(d["summary"]["total_fuel_cost"], 30.0)  # 30 gal at FAR AWAY's $1.00
        self.assertIn("FAR AWAY", d["note"])

    def test_map_page_error_has_error_status(self):
        r = self.client.get("/map/", {"start": "Toronto, ON", "finish": "Denver, CO"})
        self.assertContains(r, "not a US location", status_code=400)

    def test_post_json(self):
        r = self.client.post("/api/route/", {"start": "Chicago, IL", "finish": "Denver, CO"},
                             content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)

    def test_validation_errors(self):
        self.assertEqual(self.client.get("/api/route/", {"finish": "Denver, CO"}).status_code, 400)
        r = self.client.get("/api/route/", {"start": "Chicago, IL", "finish": "Denver, CO", "stop_penalty": "x"})
        self.assertEqual(r.status_code, 400)
        r = self.client.post("/api/route/", "not json", content_type="application/json")
        self.assertEqual(r.status_code, 400)

    def test_map_page_renders(self):
        r = self.client.get("/map/", {"start": "Chicago, IL", "finish": "Denver, CO"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "IOWA CHEAP")

    def test_repeat_request_is_served_from_plan_cache(self):
        params = {"start": "Chicago, IL", "finish": "Denver, CO"}
        first = self.client.get("/api/route/", params).json()
        second = self.client.get("/api/route/", params).json()
        self.assertEqual(self.get_route.call_count, 1)
        self.assertFalse(first["meta"]["cached"])
        self.assertTrue(second["meta"]["cached"])
        self.assertEqual(second["meta"]["external_calls"], 0)
        self.assertEqual(first["summary"], second["summary"])

    @override_settings(RATE_LIMIT_PER_MINUTE=2)
    def test_rate_limit(self):
        codes = [self.client.get("/api/route/", {"finish": "x"}).status_code for _ in range(3)]
        self.assertEqual(codes, [400, 400, 429])

    def test_bad_inputs(self):
        cases = [
            {"start": "x" * 201, "finish": "Denver, CO"},
            {"start": "Chicago, IL", "finish": "Denver, CO", "stop_penalty": "nan"},
            {"start": "Chicago, IL", "finish": "Denver, CO", "stop_penalty": "-1"},
        ]
        for params in cases:
            self.assertEqual(self.client.get("/api/route/", params).status_code, 400, params)
        for body in ("[1, 2]", '{"start": 5, "finish": "Denver, CO"}', "\xff"):
            r = self.client.post("/api/route/", body, content_type="application/json")
            self.assertEqual(r.status_code, 400, body)
        self.assertEqual(self.client.put("/api/route/").status_code, 405)

    def test_map_page_sends_strict_csp(self):
        r = self.client.get("/map/")
        csp = r.headers["Content-Security-Policy"]
        self.assertIn("default-src 'none'", csp)
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertEqual(r.headers["X-Frame-Options"], "DENY")


class UpstreamErrorTests(TestCase):
    """Upstream failures must never echo URLs, keys or upstream text to the client."""

    FAKE_KEY = "fake-key-for-tests"

    def setUp(self):
        cache.clear()

    @staticmethod
    def ors_response(first_country=214):
        fake = mock.Mock(status_code=200)
        fake.json.return_value = {"features": [{
            "geometry": {"coordinates": [[-87.6, 41.8], [-95.0, 41.0], [-104.9, 39.7]]},
            "properties": {"summary": {"distance": 1.6e6, "duration": 5e4},
                           "extras": {"countryinfo": {"values": [[0, 1, first_country], [1, 2, 214]]}}}}]}
        return fake

    @override_settings(ORS_API_KEY=FAKE_KEY)
    def test_coordinates_in_canada_are_rejected(self):
        with (mock.patch.object(routing._http, "post", return_value=self.ors_response(first_country=35)),
              self.assertRaisesRegex(RoutingError, "not inside the USA")):
            get_route(resolve("43.65, -79.38"), resolve("Denver, CO"))

    @override_settings(ORS_API_KEY=FAKE_KEY)
    def test_osrm_is_the_backup_when_ors_is_down(self):
        osrm = mock.Mock()
        osrm.json.return_value = {"code": "Ok", "routes": [
            {"geometry": {"coordinates": [[-87.6, 41.8], [-104.9, 39.7]]}, "distance": 1.6e6, "duration": 5e4}]}
        with (mock.patch.object(routing._http, "post", side_effect=requests.ConnectionError),
              mock.patch.object(routing._http, "get", return_value=osrm)):
            route = get_route(resolve("Chicago, IL"), resolve("Denver, CO"))
        self.assertIn("osrm", route.provider)

    @override_settings(ORS_API_KEY=FAKE_KEY)
    def test_routing_failure_does_not_leak_key_or_url(self):
        resp = requests.Response()
        resp.status_code = 500
        exc = requests.HTTPError(f"500 for url: https://x/?api_key={self.FAKE_KEY}", response=resp)
        start, finish = resolve("Chicago, IL"), resolve("Denver, CO")
        with (mock.patch.object(routing._http, "post", side_effect=exc),
              mock.patch.object(routing._http, "get", side_effect=exc),
              self.assertRaises(RoutingError) as ctx):
            get_route(start, finish)
        self.assertEqual(ctx.exception.status, 502)
        self.assertNotIn(self.FAKE_KEY, str(ctx.exception))
        self.assertNotIn("http", str(ctx.exception))

    @override_settings(ORS_API_KEY=FAKE_KEY)
    def test_key_is_sent_in_header_not_url(self):
        with mock.patch.object(routing._http, "post", return_value=self.ors_response()) as post:
            get_route(resolve("Chicago, IL"), resolve("Denver, CO"))
        (url,), kwargs = post.call_args
        self.assertNotIn(self.FAKE_KEY, url)
        self.assertEqual(kwargs["headers"]["Authorization"], self.FAKE_KEY)

    def test_geocoder_failure_does_not_leak(self):
        with mock.patch.object(routing._http, "get", side_effect=requests.ConnectionError("https://secret-url")):
            r = self.client.get("/api/route/", {"start": "10 Main Street Springfield", "finish": "Denver, CO"})
        self.assertEqual(r.status_code, 502)
        self.assertNotIn("secret-url", r.content.decode())
