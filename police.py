"""NYPD precinct station houses: the NYPD's own precinct list (name, phone, address), each address geocoded through GeoSearch."""
import re

import shapely

import db
import eligibility
import geocode
import geometry

URL = "https://www.nyc.gov/site/nypd/bureaus/patrol/precincts-landing.page"  # one table: borough subheads, then precinct rows
BOUNDARIES_URL = "https://data.cityofnewyork.us/resource/y76i-bdw7.geojson"  # Police Precincts (NYC Open Data), one per precinct
NAMED = {"Midtown South Precinct": 14, "Midtown North Precinct": 18, "Central Park Precinct": 22}  # the rest are "41st Precinct"


def cleanAddress(address):
    """Make an NYPD address geocodable: drop fractions ("19 1/2 Pitt") and zero-pad Queens house numbers ("64-2" -> "64-02")."""
    return re.sub(r"\b(\d+)-(\d)\b", r"\g<1>-0\2", re.sub(r" \d+/\d+", "", address))


def parsePage(page):
    """
    Read the precincts off the NYPD's precinct page.
    :param page: str. HTML of the page at URL
    :return: list of dict. name, phone, address and borough of each precinct, in page order
    """
    answer, borough = [], None
    for row in eligibility.tableText(page).split("\n")[1:]:  # header row skipped
        cells = row.split(" | ")
        if len(cells) == 1:
            borough = cells[0]  # a borough subhead row
            continue
        answer.append({"name": cells[0], "phone": cells[1], "address": cells[2], "borough": borough})
    return answer


def precincts():
    """Every precinct on the NYPD's page (downloaded once, then cached), without coordinates."""
    return parsePage(db.cachedGet("police:precincts", URL, text=True))


def locate(precinct):
    """
    Add coordinates to a precinct, geocoding its address, or its name when GeoSearch doesn't know the address (Central
    Park's "86th St & Transverse Road" is found as "Central Park Precinct").
    :param precinct: dict. a precinct from parsePage
    :return: dict. the precinct with lat and lon added, or None if neither address nor name is found
    """
    found = geocode.geocode(f"{cleanAddress(precinct['address'])}, {precinct['borough']}, NY")
    found = found if found is not None else geocode.geocode(f"{precinct['name']}, {precinct['borough']}")
    return {**precinct, "lat": found["lat"], "lon": found["lon"]} if found is not None else None


def number(precinct):
    """The number of a precinct from its name on the NYPD's page: "41st Precinct" -> 41, "Central Park Precinct" -> 22."""
    return NAMED[precinct["name"]] if precinct["name"] in NAMED else int(re.match(r"\d+", precinct["name"]).group())


def boundaries():
    """Every precinct's boundary (downloaded once, then cached), as a dict of precinct number -> shapely geometry."""
    features = db.cachedGet("police:boundaries", BOUNDARIES_URL)["features"]
    return dict(zip((int(f["properties"]["precinct"]) for f in features), geometry.toShapes(features)))


def nearby(precincts, shapes, area, lat, lon):
    """
    The precincts serving an area: those whose boundary overlaps it, and the station house nearest the address, wherever it is.
    :param precincts: list of dict. located precincts, from locate
    :param shapes: dict of int -> shapely geometry. precinct boundaries, from boundaries
    :param area: shapely geometry. the searched area
    :param lat: float. latitude of the address
    :param lon: float. longitude of the address
    :return: list of dict. the precincts, in their page order
    """
    nearest = min(precincts, key=lambda p: geometry.meters(lat, lon, p["lat"], p["lon"]))
    return [p for p in precincts if p is nearest or number(p) in shapes and shapely.intersects(shapes[number(p)], area)]
