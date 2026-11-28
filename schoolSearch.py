"""Access to schoolsearch.schools.nyc: the school directory and the district/zone polygons behind its map."""
import math

import db

DATA = "https://ws.schools.nyc/schooldata/"  # school directory API (found in the site's /Home config)
MAP = "https://maps.schools.nyc/giswebadaptor/rest/services/SchoolSearch/"  # ArcGIS map services used by the site
BOROUGHS = "KMXQR"  # Brooklyn, Manhattan, Bronx, Queens, Staten Island
LAYERS = {"district": "BLUEBoroughs", "elementary": "ElemZones3", "middle": "MidZones3", "high": "HSZones"}
EARTH_RADIUS = 6378137  # metres, Web Mercator sphere


def polygons(layer):
    """Return the GeoJSON features (lat/lon) of a layer in LAYERS: 33 districts or every zone of one level."""
    return db.cachedGet(f"polygons:{layer}",
                        f"{MAP}{LAYERS[layer]}/MapServer/0/query",
                        params = {"where": "1=1", "outFields": "*", "outSR": 4326, "f": "geojson"},
                        )["features"]


def schools():
    """Return every school in the directory, across all five boroughs, as the API's dicts."""
    return [s for b in BOROUGHS
            for s in db.cachedGet(f"schools:{b}", f"{DATA}GetSchools", params={"search": "", "borough": b, "grade": ""})]


def mercatorToLatLon(x, y):
    """Convert the directory's Web Mercator (EPSG:3857) x/y strings to (lat, lon) degrees."""
    x, y = float(x), float(y)
    return math.degrees(2 * math.atan(math.exp(y / EARTH_RADIUS)) - math.pi / 2), math.degrees(x / EARTH_RADIUS)
