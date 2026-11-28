"""Address -> coordinates through NYC GeoSearch (NYC Planning, built on the city's PAD address data; free, no key)."""
import requests

import db

URL = "https://geosearch.planninglabs.nyc/v2/"  # + "search" (best match) or "autocomplete" (type-ahead)
MIN_TYPED = 3  # characters typed before suggestions are requested


def toLocation(feature):
    """Convert a GeoSearch GeoJSON feature to a dict with lat, lon and label (normalised address)."""
    lon, lat = feature["geometry"]["coordinates"]
    return {"lat": lat, "lon": lon, "label": feature["properties"]["label"]}


def geocode(address):
    """
    Geocode a NYC address.
    :param address: str. free-text address, e.g. "280 Albany Ave, Brooklyn"
    :return: dict with lat, lon and label (GeoSearch's normalised address), or None when nothing matches
    """
    features = db.cachedGet(f"geocode:{address.strip().lower()}", f"{URL}search", params={"text": address, "size": 1})["features"]
    return toLocation(features[0]) if features else None


def suggest(typed):
    """
    Type-ahead address suggestions for the search box (not cached: every keystroke is a new query).
    :param typed: str. what the user has typed so far
    :return: list of (label, location dict) tuples, the searchbox's (display, value) format
    """
    if len(typed.strip()) < MIN_TYPED:
        return []
    response = requests.get(f"{URL}autocomplete", params={"text": typed}, headers=db.HEADERS, timeout=db.TIMEOUT)
    response.raise_for_status()
    return [(f["properties"]["label"], toLocation(f)) for f in response.json()["features"]]


def schoolAddress(school):
    """Build a geocodable address string from a school-directory record."""
    return f"{school['primaryAddressLine']}, {school['boroughName']}, NY {school['zip']}"
