# Fuel Route Optimizer

A Django REST API + interactive map that finds the most cost-effective fuel stops along any US driving route.

## Features

- Accepts any US start and end location by name
- Returns the full driving route with GeoJSON geometry
- Selects optimal fuel stops using a **greedy partial-fill algorithm** (beats naive "fill every stop")
- Assumes 500-mile max range and 10 MPG
- Caches geocoding and route results — repeat requests make **zero external API calls**
- Interactive Leaflet map at `/map/` with dark-mode UI, clickable stop cards, and popup details

## Tech Stack

| Component        | Choice                           |
|------------------|----------------------------------|
| Framework        | Django 5 + Django REST Framework |
| Routing          | OSRM (free, no API key)          |
| Geocoding        | Photon / OpenStreetMap (free)    |
| Spatial analysis | Shapely                          |
| City coordinates | `zipcodes` package (offline)     |
| Caching          | Django LocMemCache (→ Redis)     |
| Map frontend     | Leaflet.js                       |

## Setup

### 1. Install dependencies
```bash
pip install -r requirements.txt
```

### 2. Run migrations
```bash
python manage.py migrate
```

### 3. Load fuel station data
```bash
python manage.py load_fuel_stations --file data/fuelpricesforbeassessment.xlsx
```
Loads 7,531 stations with city-level coordinates using the bundled ZIP code database — no API calls required.

### 4. Start the server
```bash
python manage.py runserver
```

## Usage

### Interactive map
Open **http://localhost:8000/map/** in your browser. Enter start and end locations, click Plan Route.

### REST API

**`POST /api/route/`**

```json
// With geocoding (2 Photon calls + 1 OSRM call)
{ "start": "Chicago, IL", "end": "Dallas, TX" }

// With raw coordinates (1 OSRM call only)
{
  "start": "Chicago, IL", "start_lat": 41.8781, "start_lng": -87.6298,
  "end":   "Dallas, TX",  "end_lat":  32.7767,  "end_lng":  -96.7970
}
```

**Response:**
```json
{
  "start_location": "Chicago, IL",
  "end_location": "Dallas, TX",
  "total_distance_miles": 924.4,
  "duration_hours": 13.5,
  "vehicle": { "max_range_miles": 500, "mpg": 10, "tank_capacity_gallons": 50 },
  "fuel_summary": {
    "total_stops": 3,
    "total_gallons_purchased": 43.2,
    "total_fuel_cost_usd": 128.74,
    "average_price_per_gallon": 2.981
  },
  "fuel_stops": [
    {
      "name": "QUIKTRIP #605",
      "city": "Saint Louis", "state": "MO",
      "lat": 38.63, "lng": -90.20,
      "price_per_gallon": 2.899,
      "gallons_purchased": 26.19,
      "cost_usd": 75.94,
      "miles_from_start": 261.9,
      "fill_strategy": "partial"
    }
  ],
  "route_geojson": { "type": "LineString", "coordinates": [...] },
  "meta": { "response_time_ms": 312, "candidate_stations_evaluated": 184, "search_corridor_miles": 20 }
}
```

**`GET /api/cache/`** — inspect cache state

## Algorithm

1. **Geocode** start + end via Photon (cached indefinitely after first call)
2. **Get route** from OSRM (cached 24 hrs after first call)
3. **Filter stations** within 20 miles of route polyline (bounding box SQL + Shapely)
4. **Deduplicate** stations at the same city coordinate (keep cheapest per location)
5. **Greedy partial-fill**:
   - Start with a full tank (50 gal)
   - At each stop, look one full tank ahead
   - If a cheaper station exists within range → buy only enough to reach it
   - If current stop is cheapest in range → fill to full
   - Repeat until destination is within range

**API calls per request:** 3 max (cold) · 0 (warm cache)

## Running Tests
```bash
python manage.py test routing -v 2
```
44 tests covering model, algorithm, clients, caching, and API views.
