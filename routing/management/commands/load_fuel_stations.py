"""
Management command to load fuel stations from Excel into the database.

Usage:
    python manage.py load_fuel_stations
    python manage.py load_fuel_stations --file path/to/custom.xlsx
    python manage.py load_fuel_stations --clear
"""

import pandas as pd
import zipcodes
from django.core.management.base import BaseCommand
from routing.models import FuelStation

# Coarse fallback: geographic center of each US state.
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


def build_city_lookup() -> dict:
    """
    Build a (city_lower, state) -> (lat, lng) lookup from the bundled
    zipcodes package (42k US ZIP codes, no network calls required).
    Where a city spans multiple ZIP codes, coordinates are averaged.
    """
    accumulator = {}
    for z in zipcodes.list_all():
        if not (z.get('lat') and z.get('long') and z.get('city') and z.get('state')):
            continue
        key = (z['city'].lower(), z['state'].upper())
        lat, lng = float(z['lat']), float(z['long'])
        if key not in accumulator:
            accumulator[key] = [lat, lng, 1]
        else:
            accumulator[key][0] += lat
            accumulator[key][1] += lng
            accumulator[key][2] += 1

    return {k: (v[0] / v[2], v[1] / v[2]) for k, v in accumulator.items()}


class Command(BaseCommand):
    help = "Load fuel stations from Excel into the database."

    def add_arguments(self, parser):
        parser.add_argument(
            '--file',
            default='data/fuelpricesforbeassessment.xlsx',
            help='Path to the fuel prices Excel file',
        )
        parser.add_argument(
            '--clear',
            action='store_true',
            default=False,
            help='Clear existing fuel stations before loading',
        )

    def handle(self, *args, **options):
        if options['clear']:
            deleted, _ = FuelStation.objects.all().delete()
            self.stdout.write(f"Cleared {deleted} existing stations.")

        filepath = options['file']
        self.stdout.write(f"Reading: {filepath}")
        df = pd.read_excel(filepath)
        df.columns = ['truckstop_id', 'name', 'address', 'city', 'state', 'rack_id', 'retail_price']
        df = df.dropna(subset=['retail_price', 'city', 'state'])
        df['city'] = df['city'].str.strip()
        df['state'] = df['state'].str.strip().str.upper()
        df['address'] = df['address'].fillna('').str.strip()
        self.stdout.write(f"Loaded {len(df)} rows from Excel.")

        # Build city-level coordinate lookup (offline, no API calls)
        self.stdout.write("Building city coordinate lookup from ZIP code database...")
        city_lookup = build_city_lookup()
        self.stdout.write(f"ZIP code database covers {len(city_lookup):,} US city/state combinations.")

        # Map each station to coordinates
        stations = []
        state_fallbacks = 0
        skipped = 0

        for _, row in df.iterrows():
            key = (row['city'].lower(), row['state'])

            if key in city_lookup:
                lat, lng = city_lookup[key]
            elif row['state'] in STATE_CENTERS:
                # Canadian cities or unrecognised states: fall back to state center
                lat, lng = STATE_CENTERS[row['state']]
                state_fallbacks += 1
            else:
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
            f"\nDone! Loaded {len(stations):,} fuel stations."
        ))
        self.stdout.write(f"  City-level coordinates : {len(stations) - state_fallbacks:,}")
        self.stdout.write(f"  State-center fallbacks : {state_fallbacks:,}")
        self.stdout.write(f"  Skipped (no coords)    : {skipped:,}")
