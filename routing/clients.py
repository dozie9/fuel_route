"""
External API clients with transparent caching.

Geocoding (Photon) and routing (OSRM) results are cached so that:
  - Repeated requests for the same locations make zero external API calls
  - First-time requests: max 3 calls (2 geocoding + 1 routing)
  - All subsequent identical requests: 0 calls

Cache backends (configured in settings.py):
  - Development : LocMemCache (in-process, zero infrastructure)
  - Production  : swap to Redis with one settings change
"""

import hashlib
import requests
from django.core.cache import cache
from django.conf import settings

PHOTON_URL = "https://photon.komoot.io/api/"
OSRM_URL   = "https://router.project-osrm.org/route/v1/driving"
HEADERS    = {"User-Agent": "FuelRouteApp/1.0"}


def _cache_key(*parts) -> str:
    """Build a safe, deterministic cache key from arbitrary parts."""
    raw = ":".join(str(p) for p in parts)
    return "fuel_route:" + hashlib.md5(raw.encode()).hexdigest()


def geocode(location: str) -> tuple[float, float]:
    """
    Convert a location string (e.g. "Chicago, IL") to (lat, lng).

    Cache: indefinite — city coordinates never change.
    On cache hit: 0 API calls.
    On cache miss: 1 Photon API call, result stored for future requests.
    """
    key = _cache_key("geocode", location.lower().strip())
    cached = cache.get(key)
    if cached is not None:
        return tuple(cached)

    params = {"q": location, "limit": 5, "lang": "en"}
    resp = requests.get(PHOTON_URL, params=params, headers=HEADERS, timeout=10)
    resp.raise_for_status()
    features = resp.json().get("features", [])

    if not features:
        raise ValueError(f"Could not geocode location: '{location}'")

    # Prefer US results
    for feature in features:
        if feature.get("properties", {}).get("country_code", "").lower() == "us":
            coords = feature["geometry"]["coordinates"]
            result = (float(coords[1]), float(coords[0]))
            cache.set(key, result, timeout=settings.GEOCODE_CACHE_TTL)
            return result

    coords = features[0]["geometry"]["coordinates"]
    result = (float(coords[1]), float(coords[0]))
    cache.set(key, result, timeout=settings.GEOCODE_CACHE_TTL)
    return result


def get_route(start_lat: float, start_lng: float,
              end_lat: float, end_lng: float) -> dict:
    """
    Get driving route from OSRM between two coordinates.

    Cache: 24 hours — road networks don't change day-to-day.
    On cache hit: 0 API calls.
    On cache miss: 1 OSRM API call, result stored for 24 hours.

    Returns dict with distance_miles, duration_seconds, geometry, waypoints.
    """
    key = _cache_key("route", round(start_lat, 4), round(start_lng, 4),
                               round(end_lat, 4),   round(end_lng, 4))
    cached = cache.get(key)
    if cached is not None:
        return cached

    coords = f"{start_lng},{start_lat};{end_lng},{end_lat}"
    resp = requests.get(
        f"{OSRM_URL}/{coords}",
        params={"overview": "full", "geometries": "geojson", "steps": "false"},
        headers=HEADERS,
        timeout=15,
    )
    resp.raise_for_status()
    data = resp.json()

    if data.get("code") != "Ok":
        raise ValueError(f"OSRM routing failed: {data.get('message', 'unknown error')}")

    route = data["routes"][0]
    result = {
        "distance_miles": round(route["distance"] / 1609.344, 2),
        "duration_seconds": route["duration"],
        "geometry": route["geometry"],
        "waypoints": [
            {"lat": wp["location"][1], "lng": wp["location"][0]}
            for wp in data["waypoints"]
        ],
    }

    cache.set(key, result, timeout=settings.ROUTE_CACHE_TTL)
    return result


def get_cache_stats() -> dict:
    """
    Return cache hit/miss info for the current process.
    Useful for monitoring and the Loom demo.
    """
    from django.core.cache import caches
    backend = caches["default"]
    # LocMemCache exposes _cache for introspection
    if hasattr(backend, '_cache'):
        return {
            "backend": "LocMemCache",
            "entries": len(backend._cache),
        }
    return {"backend": str(type(backend).__name__)}
