"""Crimes reported to the NYPD this year (NYPD Complaint Data, year to date): felonies and misdemeanors near a point."""
import json
import math

import shapely
import shapely.geometry

import db
import geometry

URL = "https://data.cityofnewyork.us/resource/5uac-w243.json"  # NYPD Complaint Data Current (Year To Date), quarterly
CATEGORIES = ["FELONY", "MISDEMEANOR"]  # law_cat_cd values counted, in the order of every count pair
RADIUS = 402  # metres around a school: a quarter mile, the reach of a school speed zone
LIMIT = 1_000_000  # rows per query, above the ~100,000 distinct (location, category) pairs a year


def toPoints(rows):
    """
    Merge rows of (latitude, longitude, law_cat_cd, n) into one entry per location. NYPD snaps every complaint to its block's
    midpoint or nearest intersection, so ~360,000 complaints a year sit on ~70,000 locations.
    :param rows: list of dict. the grouped query's rows
    :return: list of [lat, lon, felonies, misdemeanors]
    """
    answer = {}  # (lat, lon) -> [felonies, misdemeanors]
    for r in rows:
        answer.setdefault((float(r["latitude"]), float(r["longitude"])), [0, 0])[CATEGORIES.index(r["law_cat_cd"])] += int(r["n"])
    return [[lat, lon, *counts] for (lat, lon), counts in answer.items()]


def points(today):
    """Every location with felonies or misdemeanors reported this year, citywide, as from toPoints; downloaded once a day."""
    return db.dailyGet("crime", today, URL,
                       params = {"$select": "latitude, longitude, law_cat_cd, count(*) AS n",
                                 "$where": f"law_cat_cd IN ({', '.join(repr(c) for c in CATEGORIES)}) AND latitude IS NOT NULL",
                                 "$group": "latitude, longitude, law_cat_cd",
                                 "$limit": LIMIT},
                       parse = lambda content: toPoints(json.loads(content)),
                       )


def reportDates(today):
    """First and last report dates (ISO, e.g. "2026-09-30") of the year-to-date data, as last published; fetched once a day."""
    row = db.dailyGet("crimeDates", today, URL, params={"$select": "min(rpt_dt) AS first, max(rpt_dt) AS last"})[0]
    return row["first"][:10], row["last"][:10]


def index(locations):
    """STRtree over the locations' (lon, lat) points, for nearby."""
    return shapely.STRtree([shapely.geometry.Point(lon, lat) for lat, lon, *_counts in locations])


def most(counts):
    """The most felonies and the most misdemeanors among count pairs (as from nearby), each at least 1: a bar scale's top."""
    return [max(max((c[i] for c in counts), default=1), 1) for i in range(len(CATEGORIES))]


def nearby(locations, tree, lat, lon, radius=RADIUS):
    """
    Felonies and misdemeanors reported within radius metres of a point.
    :param locations: list of [lat, lon, felonies, misdemeanors]. as from points
    :param tree: shapely.STRtree. from index(locations)
    :param lat: float. latitude of the point
    :param lon: float. longitude of the point
    :param radius: float. metres
    :return: [int, int]. felonies, misdemeanors
    """
    reach = radius / geometry.METERS_PER_DEGREE / math.cos(math.radians(lat))  # degrees of longitude, wider than of latitude
    hits = [locations[i] for i in tree.query(shapely.geometry.Point(lon, lat).buffer(reach))
            if geometry.meters(lat, lon, locations[i][0], locations[i][1]) <= radius]
    return [sum(h[2] for h in hits), sum(h[3] for h in hits)]
