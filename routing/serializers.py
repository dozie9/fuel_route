from rest_framework import serializers


class RouteRequestSerializer(serializers.Serializer):
    start = serializers.CharField(
        help_text="Start location name e.g. 'Chicago, IL'"
    )
    end = serializers.CharField(
        help_text="End location name e.g. 'Dallas, TX'"
    )
    # Optional raw coordinates — bypasses geocoding entirely
    start_lat = serializers.FloatField(required=False, help_text="Optional: start latitude")
    start_lng = serializers.FloatField(required=False, help_text="Optional: start longitude")
    end_lat = serializers.FloatField(required=False, help_text="Optional: end latitude")
    end_lng = serializers.FloatField(required=False, help_text="Optional: end longitude")


class FuelStopSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    name = serializers.CharField()
    address = serializers.CharField()
    city = serializers.CharField()
    state = serializers.CharField()
    lat = serializers.FloatField()
    lng = serializers.FloatField()
    price_per_gallon = serializers.FloatField()
    gallons_purchased = serializers.FloatField()
    cost_usd = serializers.FloatField()
    miles_from_start = serializers.FloatField()


class RouteResponseSerializer(serializers.Serializer):
    start_location = serializers.CharField()
    end_location = serializers.CharField()
    total_distance_miles = serializers.FloatField()
    total_gallons = serializers.FloatField()
    total_fuel_cost = serializers.FloatField()
    duration_hours = serializers.FloatField()
    fuel_stops = FuelStopSerializer(many=True)
    route_geojson = serializers.DictField()
