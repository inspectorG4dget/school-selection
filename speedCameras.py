"""
School-zone speed cameras, located from the Department of Finance's ticket data (NYC publishes no list of camera locations):
each speed camera ticket names its camera's place as street text, which NYC Geoclient's intersection lookup turns into a point.
"""
import datetime
import json
import math
import os
import re
import string

import db
import geometry

CATALOG_URL = "https://api.us.socrata.com/api/catalog/v1"  # Socrata's dataset search, with each dataset's last update
TITLE = "Parking Violations Issued - Fiscal Year {}"  # one dataset per fiscal year (July to June), named by the year it ends
RESOURCE_URL = "https://data.cityofnewyork.us/resource/{}.json"
GEOCLIENT_URL = "https://api.nyc.gov/geoclient/v2/intersection.json"
KEY_VARIABLE = "NYC_GEOCLIENT_KEY"  # environment variable holding the Geoclient subscription key (api-portal.nyc.gov)
SPEED_CODE = "36"  # violation_code of "PHTO SCHOOL ZN SPEED VIOLATION"
BOROUGHS = {"MN": "Manhattan", "BX": "Bronx", "BK": "Brooklyn", "QN": "Queens", "ST": "Staten Island"}  # violation_county
FIELD_LENGTH = 20  # characters per location field: longer places run on into intersecting_street, losing the space at the cut
TICKETS_TIMEOUT = 120  # seconds; a borough's month of tickets is counted in 10-30 s (a whole borough at once can time out)
LIMIT = 50_000  # rows per query, far above a borough's ~800 distinct ticket locations
BEARINGS = {"N": 0, "NE": 45, "E": 90, "SE": 135, "S": 180, "SW": 225, "W": 270, "NW": 315}  # travel direction -> compass degrees
DIRECTION_NAMES = {"N": "Northbound", "NE": "Northeastbound", "E": "Eastbound", "SE": "Southeastbound", "S": "Southbound",
                   "SW": "Southwestbound", "W": "Westbound", "NW": "Northwestbound"}
WORDS = {"ST", "AV", "AVE", "RD", "BLVD", "BL", "PL", "DR", "CT", "LN", "PKWY", "TER", "WAY", "@"}  # whole words a cut may start
KERB_OFFSET = 8  # metres a camera is drawn right of its traffic, so opposite-direction cameras at one corner don't overlap
POINT_DIGITS = 5  # lat/lon decimals (~1 m) under which spelling variants of one camera are merged


def fiscalYear(today):
    """NYC's fiscal year of a day: July to June, named by the year it ends (2026-12-09 is in FY2027)."""
    return today.year + (today.month >= 7)


def dataset(today):
    """
    The current fiscal year's ticket dataset, or the previous year's while the new one isn't published; looked up once a day.
    :param today: datetime.date. the day to look it up for
    :return: dict. id (Socrata dataset id), fiscalYear (int) and updated (the dataset's last update, ISO time)
    """
    found = {r["resource"]["name"]: r["resource"]
             for r in db.dailyGet("speedCameraDatasets", today, CATALOG_URL,
                                  params = {"domains": "data.cityofnewyork.us", "q": TITLE.format(""), "limit": 100},
                                  )["results"]}
    year = next(y for y in (fiscalYear(today), fiscalYear(today) - 1) if TITLE.format(y) in found)
    return {"id": found[TITLE.format(year)]["id"], "fiscalYear": year, "updated": found[TITLE.format(year)]["data_updated_at"]}


def version(data):
    """Cache-key version of a dataset: its id and last update, so a new month's data is downloaded once, when it appears."""
    return f"{data['id']}:{data['updated']}"


def periods(data, today):
    """
    Split a fiscal year's tickets by issue month, so each query counts few enough to finish (NYC Open Data's time grows with
    the tickets counted): one period per month from July up to the current month (or June, for a past year), plus open
    ends before July (late-filed tickets) and from the last month on.
    :param data: dict. the dataset, from dataset
    :param today: datetime.date. the day the data is for
    :return: list of [str or None, str or None]. ISO start (inclusive) and end (exclusive) dates; None is open
    """
    month, last = datetime.date(data["fiscalYear"] - 1, 7, 1), min(today.replace(day=1), datetime.date(data["fiscalYear"], 6, 1))
    starts = []
    while month <= last:
        starts.append(month.isoformat())
        month = month.replace(year=month.year + month.month // 12, month=month.month % 12 + 1)
    return [list(pair) for pair in zip([None] + starts, starts + [None])]


def tickets(data, county, period):
    """
    Speed camera tickets per location text in one borough, issued in one period; cached until the borough's cameras are built.
    :param data: dict. the dataset, from dataset
    :param county: str. borough code (a key of BOROUGHS)
    :param period: [str or None, str or None]. from periods
    :return: list of dict. street_name, intersecting_street (absent when empty) and n (tickets, as text)
    """
    start, end = period
    dates = ([] if start is None else [f"issue_date >= '{start}'"]) + ([] if end is None else [f"issue_date < '{end}'"])
    return db.cachedGet(f"speedCameraTickets:{county}:{version(data)}:{start}:{end}", RESOURCE_URL.format(data["id"]),
                        params = {"$select": "street_name, intersecting_street, count(*) AS n",
                                  "$where": " AND ".join([f"violation_code = '{SPEED_CODE}'", f"violation_county = '{county}'",
                                                          *dates]),
                                  "$group": "street_name, intersecting_street",
                                  "$limit": LIMIT},
                        timeout = TICKETS_TIMEOUT,
                        )


def forgetTickets(county):
    """Drop a borough's cached ticket counts, once its cameras are built from them."""
    db.forgetOthers(f"speedCameraTickets:{county}", "")  # every key but "", which no row has


def texts(row):
    """
    The location text of a ticket row, cut across its two fields. When street_name is full, the cut may fall mid-word
    ("27" + "TH AVE") or where a space was dropped ("E 109TH" + "ST"), so both joins are kept, the spaced one first when the
    second field starts with a whole word.
    :param row: dict. a row from tickets
    :return: list of str. candidate texts, most likely first
    """
    street, cross = row["street_name"].strip(), row.get("intersecting_street", "").strip()
    spaced = f"{street} {cross}".strip()
    if len(row["street_name"]) < FIELD_LENGTH or not cross:
        return [spaced]
    return [spaced, street + cross] if cross.split()[0] in WORDS else [street + cross, spaced]


def cleanStreet(street):
    """A street name as Geoclient reads it: dots dropped ("N. CONDUIT AVE." -> "N CONDUIT AVE"), spaces collapsed."""
    return " ".join(street.replace(".", " ").split())


def parse(text):
    """
    Read a location text: the direction of the traffic its camera faces, and either the intersection it stands at
    ("SB DITMARS BLVD @ 27TH AVE") or the block it stands on ("EB VOORHIES AVE. E 27TH ST - BROWN ST").
    :param text: str. a location text, as from texts
    :return: dict with direction (a key of BEARINGS, or None) and streets: [street, cross street] at an intersection,
             [street, from, to] on a block; None for a text in neither form (e.g. "PELHAM BAY PARK PARKING LOT")
    """
    found = re.match(r"([NSEW]{1,2})B (.+)", text)
    direction, text = found.groups() if found is not None and found.group(1) in BEARINGS else (None, text)
    if "@" in text:
        return {"direction": direction, "streets": [cleanStreet(s) for s in text.split("@", 1)]}
    found = re.match(r"(.*\S)\. +(.+)", text)  # the street, then ". " and its cross street or block (the last ". " splits)
    if found is None:
        return None
    street, rest = found.groups()
    return {"direction": direction, "streets": [cleanStreet(s) for s in [street, *re.split(r"\s*-\s*", rest, maxsplit=1)]]}


def locations(rows):
    """
    Turn ticket rows into camera locations, adding up a text's tickets over the periods; texts with no readable form are dropped.
    :param rows: list of dict. from tickets, of one or more periods
    :return: list of dict. texts (as from texts), parsed (parse of each readable text, in the same order; None if
             unreadable) and tickets (int)
    """
    counts = {}  # (street_name, intersecting_street) -> tickets
    for r in rows:
        key = (r["street_name"], r.get("intersecting_street", ""))
        counts[key] = counts.get(key, 0) + int(r["n"])
    answer = []
    for (street, cross), n in counts.items():
        candidates = texts({"street_name": street, "intersecting_street": cross})
        parsed = [parse(t) for t in candidates]
        if any(p is not None for p in parsed):
            answer.append({"texts": candidates, "parsed": parsed, "tickets": n})
    return answer


def geoclientKey():
    """The Geoclient subscription key from the environment; "" when it isn't set (the speed camera layer is then off)."""
    return os.environ.get(KEY_VARIABLE, "")


def toPoint(content):
    """Reduce Geoclient's intersection reply (bytes) to {lat, lon}, or to {message} saying why it wasn't placed (cached too)."""
    found = json.loads(content)["intersection"]
    return {"lat": found["latitude"], "lon": found["longitude"]} if "latitude" in found else {"message": found.get("message", "")}


def midpoint(points):
    """The mean lat/lon of a list of points; None for an empty list."""
    if not points:
        return None
    return {"lat": sum(p["lat"] for p in points) / len(points), "lon": sum(p["lon"] for p in points) / len(points)}


def intersection(one, two, county, compass=None):
    """
    Coordinates of the intersection of two streets in a borough, through NYC Geoclient; every answer is cached for good.
    Streets crossing twice (a loop road, a dog-leg) need a compass direction to pick a crossing: both are then asked for
    and their midpoint taken, as they lie a few hundred metres apart at most.
    :param one: str. a street name
    :param two: str. the street crossing it
    :param county: str. borough code (a key of BOROUGHS)
    :param compass: str or None. "N" or "S": which of two crossings to return
    :return: dict with lat and lon, or None when Geoclient doesn't know the intersection
    """
    answer = db.cachedGet(f"geoclient:{county}:{one}:{two}{'' if compass is None else f':{compass}'}", GEOCLIENT_URL,
                          params = {"crossStreetOne": one, "crossStreetTwo": two, "borough": BOROUGHS[county],
                                    **({} if compass is None else {"compassDirection": compass})},
                          parse = toPoint,
                          headers = {**db.HEADERS, "Ocp-Apim-Subscription-Key": geoclientKey()},
                          )
    if "lat" in answer:
        return answer
    if compass is not None or "INTERSECT TWICE" not in answer["message"]:
        return None
    return midpoint([p for p in (intersection(one, two, county, c) for c in "NS") if p is not None])


def locate(location, county):
    """
    Place a camera location: at its intersection, or at the midpoint of its block's two ends (at the one end found when the
    other isn't, e.g. a name cut short). Each candidate text is tried in turn until one is placed.
    :param location: dict. from locations
    :param county: str. borough code (a key of BOROUGHS)
    :return: dict with name (readable place), direction, tickets, lat and lon; None when no candidate is placed
    """
    for parsed in location["parsed"]:
        if parsed is None:
            continue
        street, *crosses = parsed["streets"]
        found = [p for p in (intersection(street, c, county) for c in crosses) if p is not None]
        if not found:
            continue
        names = [string.capwords(s) for s in parsed["streets"]]  # "E 109TH ST" -> "E 109th St"
        name = " & ".join(names) if len(names) == 2 else f"{names[0]} between {names[1]} & {names[2]}"
        return {"name": name, "direction": parsed["direction"], "tickets": location["tickets"], **midpoint(found)}
    return None


def merge(located):
    """
    Merge the spelling variants of each camera (places at the same point facing the same traffic), adding up their tickets
    and keeping the name of the variant with the most, then turn each camera to face its oncoming traffic and move it to that
    traffic's right-hand kerb.
    :param located: list of dict. placed locations, from locate
    :return: list of dict. name, direction, tickets, lat, lon (moved to the kerb) and angle (degrees counter-clockwise from a
             lens facing north, as deck.gl's IconLayer turns icons), busiest first
    """
    cameras = {}  # (lat, lon, direction) -> the camera's busiest variant, with every variant's tickets
    for c in sorted(located, key=lambda c: -c["tickets"]):
        key = (round(c["lat"], POINT_DIGITS), round(c["lon"], POINT_DIGITS), c["direction"])
        if key in cameras:
            cameras[key]["tickets"] += c["tickets"]
            continue
        cameras[key] = dict(c)
    answer = sorted(cameras.values(), key=lambda c: -c["tickets"])
    for c in answer:
        if c["direction"] is None:
            c["angle"] = 0  # unknown traffic: lens north, on the point itself
            continue
        travel = math.radians(BEARINGS[c["direction"]])
        c["angle"] = -(BEARINGS[c["direction"]] + 180) % 360  # the lens looks back down the street at the traffic
        c["lat"] += KERB_OFFSET * math.cos(travel + math.pi / 2) / geometry.METERS_PER_DEGREE  # right of travel: bearing + 90°
        c["lon"] += KERB_OFFSET * math.sin(travel + math.pi / 2) / geometry.METERS_PER_DEGREE / math.cos(math.radians(c["lat"]))
    return answer
