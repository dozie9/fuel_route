import json
from unittest.mock import patch, MagicMock
from django.test import TestCase, Client
from routing.models import FuelStation
from routing.utils import (
    compute_optimal_fuel_stops, haversine, deduplicate_stations,
    greedy_fuel_plan, MAX_RANGE_MILES, TANK_CAPACITY_GALLONS, MPG
)
from routing.clients import geocode, get_route


# ─── Shared fixtures ──────────────────────────────────────────────────────────

CHICAGO = (41.8781, -87.6298)
DALLAS  = (32.7767, -96.7970)

MOCK_ROUTE_GEOMETRY = {
    "type": "LineString",
    "coordinates": [
        [-87.6298, 41.8781],
        [-88.5,    41.2],
        [-89.5,    40.5],
        [-90.2,    39.8],
        [-91.5,    38.5],
        [-92.5,    37.5],
        [-93.5,    36.5],
        [-94.5,    35.5],
        [-95.5,    34.5],
        [-96.2,    33.5],
        [-96.7970, 32.7767],
    ]
}

MOCK_OSRM_RESPONSE = {
    "code": "Ok",
    "routes": [{
        "distance": 1488000,
        "duration": 48600,
        "geometry": MOCK_ROUTE_GEOMETRY,
    }],
    "waypoints": [
        {"location": [-87.6298, 41.8781], "name": "West Jackson Boulevard"},
        {"location": [-96.7970, 32.7767], "name": "Commerce Street"},
    ]
}

MOCK_PHOTON_CHICAGO = {
    "features": [{
        "geometry": {"coordinates": [-87.6298, 41.8781]},
        "properties": {"country_code": "us", "name": "Chicago"},
    }]
}

MOCK_PHOTON_DALLAS = {
    "features": [{
        "geometry": {"coordinates": [-96.7970, 32.7767]},
        "properties": {"country_code": "us", "name": "Dallas"},
    }]
}

# Stations placed exactly on mock route nodes for reliable corridor filtering
ON_ROUTE_STATIONS = [
    dict(truckstop_id=10, name="Stop A", city="OnRoute1", state="IL",
         retail_price=2.899, lat=39.80, lng=-90.20),   # node at (-90.2, 39.8)
    dict(truckstop_id=20, name="Stop B", city="OnRoute2", state="MO",
         retail_price=2.950, lat=36.50, lng=-93.50),   # node at (-93.5, 36.5)
    dict(truckstop_id=30, name="Stop C", city="OnRoute3", state="TX",
         retail_price=2.799, lat=34.50, lng=-95.50),   # node at (-95.5, 34.5)
]


def seed_on_route_stations():
    for raw in ON_ROUTE_STATIONS:
        s = raw.copy()
        FuelStation.objects.create(
            address="",
            retail_price=s.pop('retail_price'),
            lat=s.pop('lat'),
            lng=s.pop('lng'),
            **s,
        )


# ─── Model tests ──────────────────────────────────────────────────────────────

class FuelStationModelTest(TestCase):

    def setUp(self):
        FuelStation.objects.create(
            truckstop_id=1, name="Test Station", address="100 Main St",
            city="Springfield", state="IL", retail_price=3.199,
            lat=39.799, lng=-89.644,
        )

    def test_station_created(self):
        self.assertEqual(FuelStation.objects.count(), 1)

    def test_str_representation(self):
        s = FuelStation.objects.first()
        self.assertIn("Test Station", str(s))
        self.assertIn("IL", str(s))

    def test_price_stored_correctly(self):
        s = FuelStation.objects.first()
        self.assertAlmostEqual(s.retail_price, 3.199, places=3)


# ─── Haversine tests ──────────────────────────────────────────────────────────

class HaversineTest(TestCase):

    def test_same_point_is_zero(self):
        self.assertAlmostEqual(haversine(41.88, -87.63, 41.88, -87.63), 0.0)

    def test_chicago_to_dallas_approx(self):
        dist = haversine(*CHICAGO, *DALLAS)
        self.assertGreater(dist, 800)
        self.assertLess(dist, 1100)

    def test_known_distance(self):
        nyc = (40.7128, -74.0060)
        la  = (34.0522, -118.2437)
        dist = haversine(*nyc, *la)
        self.assertGreater(dist, 2300)
        self.assertLess(dist, 2600)


# ─── Deduplication tests ──────────────────────────────────────────────────────

class DeduplicationTest(TestCase):

    def _make_station(self, lat, lng, price, pos):
        return {
            'id': 1, 'name': 'X', 'address': '', 'city': 'C', 'state': 'S',
            'lat': lat, 'lng': lng, 'retail_price': price,
            'route_position_miles': pos, 'route_fraction': 0, 'perp_dist_miles': 0,
        }

    def test_keeps_cheapest_at_same_location(self):
        candidates = [
            self._make_station(39.8, -90.2, 3.499, 100),
            self._make_station(39.8, -90.2, 2.899, 100),  # cheaper, same coords
            self._make_station(39.8, -90.2, 3.199, 100),
        ]
        result = deduplicate_stations(candidates)
        self.assertEqual(len(result), 1)
        self.assertAlmostEqual(result[0]['retail_price'], 2.899)

    def test_preserves_distinct_locations(self):
        candidates = [
            self._make_station(39.8, -90.2, 2.899, 100),
            self._make_station(36.5, -93.5, 2.950, 400),
        ]
        result = deduplicate_stations(candidates)
        self.assertEqual(len(result), 2)

    def test_result_sorted_by_route_position(self):
        candidates = [
            self._make_station(36.5, -93.5, 2.950, 400),
            self._make_station(39.8, -90.2, 2.899, 100),
        ]
        result = deduplicate_stations(candidates)
        positions = [s['route_position_miles'] for s in result]
        self.assertEqual(positions, sorted(positions))


# ─── Algorithm tests ──────────────────────────────────────────────────────────

class AlgorithmTest(TestCase):

    def setUp(self):
        seed_on_route_stations()

    def test_short_route_no_stops(self):
        short_geometry = {
            "type": "LineString",
            "coordinates": [[-87.63, 41.88], [-88.99, 40.35]]
        }
        result = compute_optimal_fuel_stops(short_geometry, 41.88, -87.63, 40.35, -88.99)
        self.assertEqual(result["stops"], [])
        self.assertEqual(result["total_fuel_cost"], 0)

    def test_long_route_has_stops(self):
        result = compute_optimal_fuel_stops(MOCK_ROUTE_GEOMETRY, *CHICAGO, *DALLAS)
        self.assertGreater(len(result["stops"]), 0)

    def test_stops_in_route_order(self):
        result = compute_optimal_fuel_stops(MOCK_ROUTE_GEOMETRY, *CHICAGO, *DALLAS)
        miles = [s["miles_from_start"] for s in result["stops"]]
        self.assertEqual(miles, sorted(miles))

    def test_total_cost_matches_stops(self):
        result = compute_optimal_fuel_stops(MOCK_ROUTE_GEOMETRY, *CHICAGO, *DALLAS)
        expected = round(sum(s["cost_usd"] for s in result["stops"]), 2)
        self.assertAlmostEqual(result["total_fuel_cost"], expected, delta=0.10)

    def test_no_gap_exceeds_range(self):
        result = compute_optimal_fuel_stops(MOCK_ROUTE_GEOMETRY, *CHICAGO, *DALLAS)
        stops = result["stops"]
        prev_miles = 0.0
        for stop in stops:
            gap = stop["miles_from_start"] - prev_miles
            self.assertLessEqual(gap, MAX_RANGE_MILES,
                msg=f"Gap of {gap:.1f}mi exceeds MAX_RANGE_MILES at stop {stop['name']}")
            prev_miles = stop["miles_from_start"]

    def test_fuel_cost_and_gallons_positive(self):
        result = compute_optimal_fuel_stops(MOCK_ROUTE_GEOMETRY, *CHICAGO, *DALLAS)
        for stop in result["stops"]:
            self.assertGreater(stop["cost_usd"], 0)
            self.assertGreater(stop["gallons_purchased"], 0)

    def test_result_has_all_required_keys(self):
        result = compute_optimal_fuel_stops(MOCK_ROUTE_GEOMETRY, *CHICAGO, *DALLAS)
        for key in ['stops', 'total_fuel_cost', 'total_gallons',
                    'total_distance_miles', 'candidate_stations_found', 'corridor_miles_used']:
            self.assertIn(key, result)

    def test_fill_strategy_field_present(self):
        result = compute_optimal_fuel_stops(MOCK_ROUTE_GEOMETRY, *CHICAGO, *DALLAS)
        for stop in result["stops"]:
            self.assertIn(stop['fill_strategy'], ('full', 'partial'))


class PartialFillTest(TestCase):
    """Verify the partial-fill lookahead makes smarter choices than always filling to full."""

    def _make_station(self, price, pos):
        return {
            'id': pos, 'name': f'Station@{pos}', 'address': '', 'city': 'C', 'state': 'S',
            'lat': 0.0, 'lng': 0.0, 'retail_price': price, 'route_position_miles': pos,
            'route_fraction': pos / 1000, 'perp_dist_miles': 0,
        }

    def test_partial_fill_when_cheaper_station_ahead(self):
        """
        Route: 0 → 1000 miles
        Expensive station at 200mi, cheap station at 400mi.
        Starting full (500mi range), should stop at 200mi with partial fill
        only (just enough to reach 400mi), then fill up at 400mi cheaply.
        """
        candidates = [
            self._make_station(price=3.500, pos=200),  # expensive
            self._make_station(price=2.500, pos=400),  # cheap — should fill up here
            self._make_station(price=3.200, pos=700),  # mid price
        ]
        stops = greedy_fuel_plan(candidates, total_miles=1000)

        # Should stop at the expensive station but only do a partial fill
        stop_at_200 = next((s for s in stops if s['miles_from_start'] == 200), None)
        stop_at_400 = next((s for s in stops if s['miles_from_start'] == 400), None)

        self.assertIsNotNone(stop_at_400, "Should stop at the cheap station")

        if stop_at_200:
            self.assertEqual(stop_at_200['fill_strategy'], 'partial',
                "Should do a partial fill at the expensive station")
            self.assertLess(stop_at_200['gallons_purchased'], TANK_CAPACITY_GALLONS,
                "Partial fill must be less than a full tank")

    def test_full_fill_when_no_cheaper_ahead(self):
        """
        If current station is cheapest within range, should fill to full.
        """
        candidates = [
            self._make_station(price=2.500, pos=300),   # cheapest
            self._make_station(price=3.500, pos=500),   # more expensive ahead
        ]
        stops = greedy_fuel_plan(candidates, total_miles=800)
        stop_at_300 = next((s for s in stops if s['miles_from_start'] == 300), None)

        if stop_at_300:
            self.assertEqual(stop_at_300['fill_strategy'], 'full',
                "Should fill to full when current station is cheapest in range")

    def test_partial_fill_costs_less_than_always_full(self):
        """
        Partial-fill strategy must produce equal or lower cost than
        always filling to full at every stop.
        """
        candidates = [
            self._make_station(price=3.500, pos=200),
            self._make_station(price=2.500, pos=400),
            self._make_station(price=3.200, pos=700),
        ]
        smart_stops = greedy_fuel_plan(candidates, total_miles=1000)
        smart_cost = sum(s['cost_usd'] for s in smart_stops)

        # Naive: always fill to full
        naive_cost = 0.0
        fuel = TANK_CAPACITY_GALLONS
        prev = 0.0
        for c in candidates:
            fuel -= (c['route_position_miles'] - prev) / MPG
            fill = TANK_CAPACITY_GALLONS - fuel
            if fill > 0:
                naive_cost += fill * c['retail_price']
                fuel = TANK_CAPACITY_GALLONS
            prev = c['route_position_miles']

        self.assertLessEqual(smart_cost, naive_cost + 0.01,
            f"Smart cost ${smart_cost:.2f} should not exceed naive cost ${naive_cost:.2f}")


# ─── Client tests ─────────────────────────────────────────────────────────────

class GeocodingClientTest(TestCase):

    @patch("routing.clients.requests.get")
    def test_geocode_returns_lat_lng(self, mock_get):
        mock_get.return_value.json.return_value = MOCK_PHOTON_CHICAGO
        mock_get.return_value.raise_for_status = MagicMock()
        lat, lng = geocode("Chicago, IL")
        self.assertAlmostEqual(lat, 41.8781)
        self.assertAlmostEqual(lng, -87.6298)

    @patch("routing.clients.requests.get")
    def test_geocode_prefers_us_results(self, mock_get):
        mock_get.return_value.json.return_value = {
            "features": [
                {"geometry": {"coordinates": [2.3522, 48.8566]},
                 "properties": {"country_code": "fr", "name": "Paris"}},
                {"geometry": {"coordinates": [-95.56, 33.66]},
                 "properties": {"country_code": "us", "name": "Paris"}},
            ]
        }
        mock_get.return_value.raise_for_status = MagicMock()
        lat, lng = geocode("Paris")
        self.assertAlmostEqual(lng, -95.56)

    @patch("routing.clients.requests.get")
    def test_geocode_raises_on_empty_results(self, mock_get):
        mock_get.return_value.json.return_value = {"features": []}
        mock_get.return_value.raise_for_status = MagicMock()
        with self.assertRaises(ValueError):
            geocode("Nonexistent Place XYZ")


class RoutingClientTest(TestCase):

    @patch("routing.clients.requests.get")
    def test_get_route_returns_expected_keys(self, mock_get):
        mock_get.return_value.json.return_value = MOCK_OSRM_RESPONSE
        mock_get.return_value.raise_for_status = MagicMock()
        route = get_route(*CHICAGO, *DALLAS)
        for key in ["distance_miles", "duration_seconds", "geometry", "waypoints"]:
            self.assertIn(key, route)

    @patch("routing.clients.requests.get")
    def test_distance_calculation(self, mock_get):
        mock_get.return_value.json.return_value = MOCK_OSRM_RESPONSE
        mock_get.return_value.raise_for_status = MagicMock()
        route = get_route(*CHICAGO, *DALLAS)
        self.assertAlmostEqual(route["distance_miles"], 924.4, delta=1.0)

    @patch("routing.clients.requests.get")
    def test_raises_on_osrm_error(self, mock_get):
        from django.core.cache import cache
        cache.clear()  # prevent cached result from masking error response
        mock_get.return_value.json.return_value = {"code": "NoRoute", "message": "No route"}
        mock_get.return_value.raise_for_status = MagicMock()
        with self.assertRaises(ValueError):
            get_route(*CHICAGO, *DALLAS)


# ─── API view tests ───────────────────────────────────────────────────────────

class RouteAPIViewTest(TestCase):

    def setUp(self):
        self.client = Client()
        seed_on_route_stations()

    def _post(self, payload):
        return self.client.post(
            "/api/route/",
            data=json.dumps(payload),
            content_type="application/json",
        )

    def _patched_route(self):
        return {
            "distance_miles": 924.4, "duration_seconds": 48600,
            "geometry": MOCK_ROUTE_GEOMETRY, "waypoints": [],
        }

    @patch("routing.views.get_route")
    def test_successful_response_top_level_keys(self, mock_route):
        mock_route.return_value = self._patched_route()
        resp = self._post({
            "start": "Chicago, IL", "start_lat": 41.8781, "start_lng": -87.6298,
            "end":   "Dallas, TX",  "end_lat":  32.7767, "end_lng":  -96.7970,
        })
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        for key in ["start_location", "end_location", "total_distance_miles",
                    "duration_hours", "vehicle", "fuel_summary", "fuel_stops",
                    "route_geojson", "meta"]:
            self.assertIn(key, data, msg=f"Missing top-level key: {key}")

    @patch("routing.views.get_route")
    def test_fuel_summary_structure(self, mock_route):
        mock_route.return_value = self._patched_route()
        resp = self._post({
            "start": "Chicago, IL", "start_lat": 41.8781, "start_lng": -87.6298,
            "end":   "Dallas, TX",  "end_lat":  32.7767, "end_lng":  -96.7970,
        })
        summary = resp.json()["fuel_summary"]
        for key in ["total_stops", "total_gallons_purchased",
                    "total_fuel_cost_usd", "average_price_per_gallon"]:
            self.assertIn(key, summary)

    @patch("routing.views.get_route")
    def test_vehicle_constants_present(self, mock_route):
        mock_route.return_value = self._patched_route()
        resp = self._post({
            "start": "Chicago, IL", "start_lat": 41.8781, "start_lng": -87.6298,
            "end":   "Dallas, TX",  "end_lat":  32.7767, "end_lng":  -96.7970,
        })
        vehicle = resp.json()["vehicle"]
        self.assertEqual(vehicle["max_range_miles"], 500)
        self.assertEqual(vehicle["mpg"], 10)
        self.assertEqual(vehicle["tank_capacity_gallons"], 50)

    @patch("routing.views.get_route")
    def test_duration_hours_correct(self, mock_route):
        mock_route.return_value = self._patched_route()
        resp = self._post({
            "start": "Chicago, IL", "start_lat": 41.8781, "start_lng": -87.6298,
            "end":   "Dallas, TX",  "end_lat":  32.7767, "end_lng":  -96.7970,
        })
        self.assertAlmostEqual(resp.json()["duration_hours"], 13.5)

    @patch("routing.views.get_route")
    def test_stop_fields_complete(self, mock_route):
        mock_route.return_value = self._patched_route()
        resp = self._post({
            "start": "Chicago, IL", "start_lat": 41.8781, "start_lng": -87.6298,
            "end":   "Dallas, TX",  "end_lat":  32.7767, "end_lng":  -96.7970,
        })
        for stop in resp.json()["fuel_stops"]:
            for field in ["name", "city", "state", "lat", "lng", "price_per_gallon",
                          "gallons_purchased", "cost_usd", "miles_from_start", "fill_strategy"]:
                self.assertIn(field, stop)

    def test_missing_start_returns_400(self):
        resp = self._post({"end": "Dallas, TX"})
        self.assertEqual(resp.status_code, 400)

    def test_missing_end_returns_400(self):
        resp = self._post({"start": "Chicago, IL"})
        self.assertEqual(resp.status_code, 400)

    def test_empty_body_returns_400(self):
        resp = self._post({})
        self.assertEqual(resp.status_code, 400)

    def test_get_method_not_allowed(self):
        resp = self.client.get("/api/route/")
        self.assertEqual(resp.status_code, 405)

    @patch("routing.views.geocode")
    @patch("routing.views.get_route")
    def test_geocoding_called_when_no_raw_coords(self, mock_route, mock_geocode):
        mock_geocode.side_effect = [CHICAGO, DALLAS]
        mock_route.return_value = self._patched_route()
        resp = self._post({"start": "Chicago, IL", "end": "Dallas, TX"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(mock_geocode.call_count, 2)

    @patch("routing.views.geocode")
    @patch("routing.views.get_route")
    def test_raw_coords_skip_geocoding(self, mock_route, mock_geocode):
        mock_route.return_value = self._patched_route()
        resp = self._post({
            "start": "Chicago, IL", "start_lat": 41.8781, "start_lng": -87.6298,
            "end":   "Dallas, TX",  "end_lat":  32.7767, "end_lng":  -96.7970,
        })
        self.assertEqual(resp.status_code, 200)
        mock_geocode.assert_not_called()

    @patch("routing.views.geocode")
    def test_geocoding_failure_returns_400(self, mock_geocode):
        mock_geocode.side_effect = ValueError("Could not geocode: 'Atlantis'")
        resp = self._post({"start": "Atlantis", "end": "Dallas, TX"})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("error", resp.json())


# ─── Cache tests ──────────────────────────────────────────────────────────────

class CacheTest(TestCase):

    def setUp(self):
        from django.core.cache import cache
        cache.clear()

    def tearDown(self):
        from django.core.cache import cache
        cache.clear()

    @patch("routing.clients.requests.get")
    def test_geocode_cached_on_second_call(self, mock_get):
        """Second geocode call for the same location must not hit the network."""
        mock_get.return_value.json.return_value = MOCK_PHOTON_CHICAGO
        mock_get.return_value.raise_for_status = MagicMock()

        geocode("Chicago, IL")
        geocode("Chicago, IL")  # should be served from cache

        self.assertEqual(mock_get.call_count, 1,
            "Photon should only be called once — second call should hit cache")

    @patch("routing.clients.requests.get")
    def test_geocode_different_locations_both_called(self, mock_get):
        """Two different locations must each make their own API call."""
        mock_get.return_value.json.side_effect = [
            MOCK_PHOTON_CHICAGO, MOCK_PHOTON_DALLAS
        ]
        mock_get.return_value.raise_for_status = MagicMock()

        geocode("Chicago, IL")
        geocode("Dallas, TX")

        self.assertEqual(mock_get.call_count, 2)

    @patch("routing.clients.requests.get")
    def test_route_cached_on_second_call(self, mock_get):
        """Second route call for the same coordinates must not hit OSRM."""
        mock_get.return_value.json.return_value = MOCK_OSRM_RESPONSE
        mock_get.return_value.raise_for_status = MagicMock()

        get_route(*CHICAGO, *DALLAS)
        get_route(*CHICAGO, *DALLAS)  # should be served from cache

        self.assertEqual(mock_get.call_count, 1,
            "OSRM should only be called once — second call should hit cache")

    @patch("routing.clients.requests.get")
    def test_case_insensitive_geocode_cache(self, mock_get):
        """'chicago, il' and 'Chicago, IL' should share the same cache entry."""
        mock_get.return_value.json.return_value = MOCK_PHOTON_CHICAGO
        mock_get.return_value.raise_for_status = MagicMock()

        geocode("Chicago, IL")
        geocode("chicago, il")

        self.assertEqual(mock_get.call_count, 1,
            "Cache key should be case-insensitive")

    @patch("routing.views.get_route")
    def test_response_includes_timing(self, mock_route):
        """Response meta must include response_time_ms."""
        mock_route.return_value = {
            "distance_miles": 924.4, "duration_seconds": 48600,
            "geometry": MOCK_ROUTE_GEOMETRY, "waypoints": [],
        }
        seed_on_route_stations()
        client = Client()
        resp = client.post(
            "/api/route/",
            data=__import__('json').dumps({
                "start": "Chicago, IL", "start_lat": 41.8781, "start_lng": -87.6298,
                "end":   "Dallas, TX",  "end_lat":  32.7767, "end_lng":  -96.7970,
            }),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertIn("response_time_ms", resp.json()["meta"])

    def test_cache_stats_endpoint(self):
        """GET /api/cache/ should return 200 with cache info."""
        client = Client()
        resp = client.get("/api/cache/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("backend", resp.json())
