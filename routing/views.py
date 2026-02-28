import time

from django.shortcuts import render
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status

from routing.serializers import RouteRequestSerializer
from routing.clients import geocode, get_route, get_cache_stats
from routing.utils import compute_optimal_fuel_stops


class RouteAPIView(APIView):
    """
    POST /api/route/

    Minimal body:
        { "start": "Chicago, IL", "end": "Dallas, TX" }

    Skip geocoding with raw coordinates:
        {
            "start": "Chicago, IL",  "start_lat": 41.88, "start_lng": -87.63,
            "end":   "Dallas, TX",   "end_lat":  32.78,  "end_lng":  -96.80
        }
    """

    def post(self, request):
        t_start = time.perf_counter()

        serializer = RouteRequestSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        data = serializer.validated_data
        start = data['start']
        end   = data['end']

        try:
            # Geocode only when raw coordinates are not provided
            if 'start_lat' in data and 'start_lng' in data:
                start_lat, start_lng = data['start_lat'], data['start_lng']
                start_geocoded = False
            else:
                start_lat, start_lng = geocode(start)
                start_geocoded = True

            if 'end_lat' in data and 'end_lng' in data:
                end_lat, end_lng = data['end_lat'], data['end_lng']
                end_geocoded = False
            else:
                end_lat, end_lng = geocode(end)
                end_geocoded = True

            route = get_route(start_lat, start_lng, end_lat, end_lng)

        except ValueError as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as e:
            return Response(
                {'error': f'Routing service unavailable: {str(e)}'},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        result = compute_optimal_fuel_stops(
            geometry=route['geometry'],
            start_lat=start_lat, start_lng=start_lng,
            end_lat=end_lat,     end_lng=end_lng,
        )

        elapsed_ms = round((time.perf_counter() - t_start) * 1000)

        return Response({
            'start_location': start,
            'end_location': end,
            'total_distance_miles': result['total_distance_miles'],
            'duration_hours': round(route['duration_seconds'] / 3600, 2),
            'vehicle': {
                'max_range_miles': 500,
                'mpg': 10,
                'tank_capacity_gallons': 50,
            },
            'fuel_summary': {
                'total_stops': len(result['stops']),
                'total_gallons_purchased': result['total_gallons'],
                'total_fuel_cost_usd': result['total_fuel_cost'],
                'average_price_per_gallon': round(
                    result['total_fuel_cost'] / result['total_gallons'], 3
                ) if result['total_gallons'] > 0 else 0,
            },
            'fuel_stops': result['stops'],
            'route_geojson': route['geometry'],
            'meta': {
                'response_time_ms': elapsed_ms,
                'candidate_stations_evaluated': result['candidate_stations_found'],
                'search_corridor_miles': result['corridor_miles_used'],
            }
        })


class CacheStatsView(APIView):
    """
    GET /api/cache/
    Returns current cache state — useful for demos and debugging.
    """
    def get(self, request):
        return Response(get_cache_stats())


class MapView(APIView):
    """
    GET /map/
    Renders the interactive Leaflet map interface.
    """
    def get(self, request):
        return render(request, 'routing/map.html')
