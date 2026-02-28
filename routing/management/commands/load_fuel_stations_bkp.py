"""
Management command to load fuel stations from Excel into the database.

Usage:
    python manage.py load_fuel_stations
    python manage.py load_fuel_stations --file path/to/custom.xlsx
    python manage.py load_fuel_stations --geocode   # enables live Nominatim geocoding (slow)
"""

import time
import os
import pandas as pd
from django.core.management.base import BaseCommand
from routing.models import FuelStation

# Coarse fallback: geographic center of each US state.
# Used when city-level geocoding is unavailable or disabled.
STATE_CENTERS = {
    'AL': (32.806671, -86.791130), 'AK': (61.370716, -152.404419),
    'AZ': (33.729759, -111.431221), 'AR': (34.969704, -92.373123),
    'CA': (36.116203, -119.681564), 'CO': (39.059811, -105.311104),
    'CT': (41.597782, -72.755371), 'DE': (39.318523, -75.507141),
    'FL': (27.766279, -81.686783), 'GA': (33.040619, -83.643074),
    'HI': (21.094318, -157.498337), 'ID': (44.240459, -114.478828),
    'IL': (40.349457, -88.986137), 'IN': (39.849426, -86.258278),
    'IA': (42.011539, -93.210526), 'KS': (38.526600, -96.726486),
    'KY': (37.668140, -84.670067), 'LA': (31.169960, -91.867805),
    'ME': (44.693947, -69.381927), 'MD': (39.063946, -76.802101),
    'MA': (42.230171, -71.530106), 'MI': (43.326618, -84.536095),
    'MN': (45.694454, -93.900192), 'MS': (32.741646, -89.678696),
    'MO': (38.456085, -92.288368), 'MT': (46.921925, -110.454353),
    'NE': (41.125370, -98.268082), 'NV': (38.313515, -117.055374),
    'NH': (43.452492, -71.563896), 'NJ': (40.298904, -74.521011),
    'NM': (34.840515, -106.248482), 'NY': (42.165726, -74.948051),
    'NC': (35.630066, -79.806419), 'ND': (47.528912, -99.784012),
    'OH': (40.388783, -82.764915), 'OK': (35.565342, -96.928917),
    'OR': (44.572021, -122.070938), 'PA': (40.590752, -77.209755),
    'RI': (41.680893, -71.511780), 'SC': (33.856892, -80.945007),
    'SD': (44.299782, -99.438828), 'TN': (35.747845, -86.692345),
    'TX': (31.054487, -97.563461), 'UT': (40.150032, -111.862434),
    'VT': (44.045876, -72.710686), 'VA': (37.769337, -78.169968),
    'WA': (47.400902, -121.490494), 'WV': (38.491226, -80.954453),
    'WI': (44.268543, -89.616508), 'WY': (42.755966, -107.302490),
    'DC': (38.897438, -77.026817),
}


def geocode_cities(unique_cities, verbosity=1):
    """
    Geocode a list of (city, state) tuples using Nominatim (OpenStreetMap).
    Returns a dict: {(city, state): (lat, lng)}
    Respects Nominatim's 1 req/sec rate limit.
    """
    from geopy.geocoders import Nominatim
    from geopy.exc import GeocoderTimedOut, GeocoderServiceError

    geolocator = Nominatim(user_agent="fuel_route_app_loader")
    cache = {}

    for i, (city, state) in enumerate(unique_cities):
        query = f"{city}, {state}, USA"
        try:
            location = geolocator.geocode(query, timeout=10)
            if location:
                cache[(city, state)] = (location.latitude, location.longitude)
            else:
                # Fall back to state center
                cache[(city, state)] = STATE_CENTERS.get(state, (None, None))
        except (GeocoderTimedOut, GeocoderServiceError):
            cache[(city, state)] = STATE_CENTERS.get(state, (None, None))

        if verbosity >= 2 and i % 50 == 0:
            print(f"  Geocoded {i}/{len(unique_cities)}...")

        time.sleep(1.1)  # Nominatim rate limit: max 1 req/sec

    return cache


class Command(BaseCommand):
    help = "Load fuel stations from Excel into the database."

    def add_arguments(self, parser):
        parser.add_argument(
            '--file',
            default=os.path.join(os.path.dirname(__file__), '../../../../data/fuelpricesforbeassessment.xlsx'),
            help='Path to the fuel prices Excel file',
        )
        parser.add_argument(
            '--geocode',
            action='store_true',
            default=False,
            help='Geocode cities via Nominatim for accurate coordinates (slow, ~1hr for full dataset)',
        )
        parser.add_argument(
            '--clear',
            action='store_true',
            default=False,
            help='Clear existing fuel stations before loading',
        )

    def handle(self, *args, **options):
        filepath = options['file']
        if not os.path.exists(filepath):
            self.stderr.write(f"File not found: {filepath}")
            return

        if options['clear']:
            deleted, _ = FuelStation.objects.all().delete()
            self.stdout.write(f"Cleared {deleted} existing stations.")

        self.stdout.write(f"Reading: {filepath}")
        df = pd.read_excel(filepath)
        df.columns = ['truckstop_id', 'name', 'address', 'city', 'state', 'rack_id', 'retail_price']
        df = df.dropna(subset=['retail_price', 'city', 'state'])
        df['city'] = df['city'].str.strip()
        df['state'] = df['state'].str.strip().str.upper()
        df['address'] = df['address'].fillna('').str.strip()

        self.stdout.write(f"Loaded {len(df)} rows from Excel.")

        # Build city -> (lat, lng) lookup
        unique_cities = list(df[['city', 'state']].drop_duplicates().itertuples(index=False, name=None))
        self.stdout.write(f"Found {len(unique_cities)} unique city/state combinations.")

        if options['geocode']:
            self.stdout.write("Geocoding cities via Nominatim (this will take a while)...")
            coords_lookup = geocode_cities(unique_cities, verbosity=options['verbosity'])
        else:
            self.stdout.write("Using state-center coordinates (fast). Use --geocode for precise city coords.")
            coords_lookup = {
                (city, state): STATE_CENTERS.get(state, (None, None))
                for city, state in unique_cities
            }

        # Bulk create stations
        stations = []
        skipped = 0
        for _, row in df.iterrows():
            lat, lng = coords_lookup.get((row['city'], row['state']), (None, None))
            if lat is None:
                skipped += 1
                continue
            stations.append(FuelStation(
                truckstop_id=int(row['truckstop_id']),
                name=str(row['name']),
                address=str(row['address']),
                city=str(row['city']),
                state=str(row['state']),
                retail_price=float(row['retail_price']),
                lat=lat,
                lng=lng,
            ))

        FuelStation.objects.bulk_create(stations, batch_size=500)
        self.stdout.write(self.style.SUCCESS(
            f"Successfully loaded {len(stations)} fuel stations. Skipped {skipped} with no coordinates."
        ))
