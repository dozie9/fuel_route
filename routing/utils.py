"""
Fuel stop optimization algorithm.

Given:
- A route as a GeoJSON LineString
- A list of candidate fuel stations (from DB)
- Vehicle constraints (max range, MPG)

Returns an ordered list of recommended fuel stops with quantities and costs.

Algorithm: Greedy with partial-fill lookahead
  At each stop, check if a cheaper station exists within the next full tank's range.
  If yes  → buy just enough fuel to reach it (don't overpay here).
  If no   → fill to full (this is the cheapest fuel available for a while).
  This beats naive "always fill to full" on any route with price variation.
"""

import math
from shapely.geometry import LineString, Point
from routing.models import FuelStation

# Vehicle constants
MAX_RANGE_MILES = 500
MPG = 10
TANK_CAPACITY_GALLONS = MAX_RANGE_MILES / MPG  # 50 gallons

# Safety buffer: always keep at least this much fuel beyond what's needed to reach next stop
SAFETY_BUFFER_GALLONS = 2.0

# How close (in miles) a station must be to the route to be considered
ROUTE_CORRIDOR_MILES = 20
ROUTE_CORRIDOR_WIDE_MILES = 50  # fallback if narrow corridor yields too few stations


def haversine(lat1, lng1, lat2, lng2) -> float:
    """Return distance in miles between two lat/lng points."""
    R = 3958.8  # Earth radius in miles
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lng2 - lng1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * R * math.asin(math.sqrt(a))


def route_distance_miles(geometry: dict) -> float:
    """Calculate total route length in miles from GeoJSON LineString coordinates."""
    coords = geometry["coordinates"]
    total = 0.0
    for i in range(len(coords) - 1):
        lng1, lat1 = coords[i]
        lng2, lat2 = coords[i + 1]
        total += haversine(lat1, lng1, lat2, lng2)
    return total


def build_route_line(geometry: dict) -> LineString:
    """Convert GeoJSON LineString to Shapely LineString (lng, lat order)."""
    return LineString(geometry["coordinates"])


def project_station_onto_route(route_line: LineString, station_lat: float, station_lng: float):
    """
    Project a station point onto the route line.
    Returns (fraction along route, perpendicular distance in miles).
    """
    point = Point(station_lng, station_lat)
    fraction = route_line.project(point, normalized=True)
    closest = route_line.interpolate(fraction, normalized=True)
    perp_dist_miles = haversine(station_lat, station_lng, closest.y, closest.x)
    return fraction, perp_dist_miles


def deduplicate_stations(candidates: list[dict]) -> list[dict]:
    """
    Since stations in the same city share coordinates (city-level geocoding),
    multiple entries pile up at identical lat/lng. Keep only the cheapest
    station per unique (lat, lng) coordinate pair to avoid redundant stops.
    """
    seen = {}
    for s in candidates:
        key = (round(s['lat'], 4), round(s['lng'], 4))
        if key not in seen or s['retail_price'] < seen[key]['retail_price']:
            seen[key] = s
    # Re-sort by route position after dedup
    return sorted(seen.values(), key=lambda x: x['route_position_miles'])


def get_candidate_stations(geometry: dict, corridor_miles: float = ROUTE_CORRIDOR_MILES):
    """
    Query DB for stations within the route's bounding box, then filter
    to those within corridor_miles of the actual polyline.
    Returns (candidates list sorted by route position, total_route_miles).
    """
    coords = geometry["coordinates"]
    lngs = [c[0] for c in coords]
    lats = [c[1] for c in coords]

    # Bounding box with buffer proportional to corridor size
    buffer = max(0.35, corridor_miles / 69.0)
    min_lat, max_lat = min(lats) - buffer, max(lats) + buffer
    min_lng, max_lng = min(lngs) - buffer, max(lngs) + buffer

    candidates_qs = FuelStation.objects.filter(
        lat__gte=min_lat, lat__lte=max_lat,
        lng__gte=min_lng, lng__lte=max_lng,
    ).values('id', 'name', 'address', 'city', 'state', 'retail_price', 'lat', 'lng')

    route_line = build_route_line(geometry)
    total_route_miles = route_distance_miles(geometry)

    candidates = []
    for s in candidates_qs:
        fraction, perp_dist = project_station_onto_route(route_line, s['lat'], s['lng'])
        if perp_dist <= corridor_miles:
            candidates.append({
                **s,
                'route_fraction': fraction,
                'route_position_miles': fraction * total_route_miles,
                'perp_dist_miles': round(perp_dist, 2),
            })

    candidates.sort(key=lambda x: x['route_position_miles'])
    return candidates, total_route_miles


def compute_optimal_fuel_stops(geometry: dict, start_lat: float, start_lng: float,
                                end_lat: float, end_lng: float) -> dict:
    """
    Main entry point.

    Returns:
    {
        'stops': list of fuel stop dicts,
        'total_fuel_cost': float,
        'total_gallons': float,
        'total_distance_miles': float,
        'candidate_stations_found': int,
        'corridor_miles_used': int,
    }
    """
    # Try narrow corridor first; widen automatically if too sparse
    candidates, total_miles = get_candidate_stations(geometry, ROUTE_CORRIDOR_MILES)
    corridor_used = ROUTE_CORRIDOR_MILES

    min_stations_needed = max(1, int(total_miles / MAX_RANGE_MILES))
    if len(candidates) < min_stations_needed:
        candidates, total_miles = get_candidate_stations(geometry, ROUTE_CORRIDOR_WIDE_MILES)
        corridor_used = ROUTE_CORRIDOR_WIDE_MILES

    # Deduplicate stations at the same city coordinate
    candidates = deduplicate_stations(candidates)

    stops = greedy_fuel_plan(candidates, total_miles)

    total_cost = sum(s['cost_usd'] for s in stops)
    total_gallons = sum(s['gallons_purchased'] for s in stops)

    return {
        'stops': stops,
        'total_fuel_cost': round(total_cost, 2),
        'total_gallons': round(total_gallons, 2),
        'total_distance_miles': round(total_miles, 2),
        'candidate_stations_found': len(candidates),
        'corridor_miles_used': corridor_used,
    }


def greedy_fuel_plan(candidates: list[dict], total_miles: float) -> list[dict]:
    """
    Greedy fueling algorithm with partial-fill lookahead.

    Key improvement over naive "always fill to full":
      At each stop, look ahead one full tank's worth of range.
      If a cheaper station exists within that window, buy only enough
      to reach it (plus safety buffer) — don't overpay here.
      If no cheaper station exists ahead → fill to full.

    This minimises total spend on routes with price variation without
    sacrificing the ability to reach the destination.
    """
    if not candidates:
        return []

    current_miles = 0.0
    fuel_remaining_gallons = TANK_CAPACITY_GALLONS  # Start with a full tank
    stops = []

    while True:
        fuel_remaining_miles = fuel_remaining_gallons * MPG
        reachable_limit = current_miles + fuel_remaining_miles

        # Done if we can reach the destination on current fuel
        if reachable_limit >= total_miles:
            break

        # All stations reachable without refuelling
        reachable = [
            s for s in candidates
            if current_miles < s['route_position_miles'] <= reachable_limit
        ]

        if not reachable:
            # No stations in range — route has a gap larger than vehicle range
            break

        # --- Partial-fill lookahead ---
        # Look one full tank ahead from the cheapest reachable station
        cheapest_reachable = min(reachable, key=lambda s: s['retail_price'])
        lookahead_limit = cheapest_reachable['route_position_miles'] + MAX_RANGE_MILES

        # Is there a cheaper station within that lookahead window?
        cheaper_ahead = [
            s for s in candidates
            if (s['route_position_miles'] > cheapest_reachable['route_position_miles']
                and s['route_position_miles'] <= lookahead_limit
                and s['retail_price'] < cheapest_reachable['retail_price'])
        ]

        # Drive to the cheapest reachable station
        target = cheapest_reachable
        miles_driven = target['route_position_miles'] - current_miles
        gallons_used = miles_driven / MPG
        fuel_remaining_gallons -= gallons_used

        if cheaper_ahead:
            # Buy just enough to reach the cheapest station ahead (+ safety buffer)
            closest_cheaper = min(cheaper_ahead, key=lambda s: s['route_position_miles'])
            miles_to_next = closest_cheaper['route_position_miles'] - target['route_position_miles']
            gallons_needed = (miles_to_next / MPG) + SAFETY_BUFFER_GALLONS
            gallons_to_fill = max(0.0, min(gallons_needed - fuel_remaining_gallons,
                                           TANK_CAPACITY_GALLONS - fuel_remaining_gallons))
        else:
            # No cheaper station ahead within range — fill to full here
            gallons_to_fill = TANK_CAPACITY_GALLONS - fuel_remaining_gallons

        # Skip stop if we're already carrying enough fuel (no fill needed)
        if gallons_to_fill < 0.5:
            current_miles = target['route_position_miles']
            fuel_remaining_gallons = min(fuel_remaining_gallons, TANK_CAPACITY_GALLONS)
            continue

        cost = round(gallons_to_fill * target['retail_price'], 2)

        stops.append({
            'id': target['id'],
            'name': target['name'],
            'address': target['address'],
            'city': target['city'],
            'state': target['state'],
            'lat': target['lat'],
            'lng': target['lng'],
            'price_per_gallon': round(target['retail_price'], 3),
            'gallons_purchased': round(gallons_to_fill, 2),
            'cost_usd': cost,
            'miles_from_start': round(target['route_position_miles'], 1),
            'fill_strategy': 'partial' if cheaper_ahead else 'full',
        })

        current_miles = target['route_position_miles']
        fuel_remaining_gallons = min(
            fuel_remaining_gallons + gallons_to_fill,
            TANK_CAPACITY_GALLONS
        )

    return stops


def compute_naive_cost(total_miles: float, candidates: list[dict]) -> float:
    """
    Compute what the trip would cost if you filled up fully at every
    station along the route (regardless of price). Used to calculate savings.
    """
    if not candidates:
        return 0.0

    current_miles = 0.0
    fuel_remaining = TANK_CAPACITY_GALLONS
    total_cost = 0.0

    for station in candidates:
        pos = station['route_position_miles']
        if pos <= current_miles:
            continue
        gallons_used = (pos - current_miles) / MPG
        fuel_remaining = max(0.0, fuel_remaining - gallons_used)
        gallons_to_fill = TANK_CAPACITY_GALLONS - fuel_remaining
        if gallons_to_fill > 0.1:
            total_cost += gallons_to_fill * station['retail_price']
            fuel_remaining = TANK_CAPACITY_GALLONS
        current_miles = pos
        if current_miles >= total_miles:
            break

    return round(total_cost, 2)
