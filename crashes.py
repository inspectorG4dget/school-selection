"""Pedestrian crashes from the NYPD's Motor Vehicle Collisions open data: where pedestrians were hurt or killed, and how often."""
import datetime
import json

import shapely

import db

URL = "https://data.cityofnewyork.us/resource/h9gi-nx95.json"  # Motor Vehicle Collisions - Crashes (NYC Open Data, daily)
MAX_MONTHS = 36  # most history offered; one download covers it
DAYS_PER_MONTH = 30.44  # average month
PLACE_DIGITS = 4  # lat/lon decimals that group crashes into one place (~10 m: an intersection or a stretch of block)
LIMIT = 500_000  # rows per query, far above MAX_MONTHS of pedestrian crashes (~9,000 a year)
FIELDS = ["crash_date", "latitude", "longitude", "on_street_name", "cross_street_name", "off_street_name",
          "number_of_pedestrians_injured", "number_of_pedestrians_killed"]


def toCrash(row):
    """Reduce a crash row to its date, lat, lon, pedestrians injured and killed, and place (cross streets, else address)."""
    streets = [row[k].strip().title() for k in ("on_street_name", "cross_street_name") if row.get(k, "").strip()]
    return {"date": row["crash_date"][:10], "lat": float(row["latitude"]), "lon": float(row["longitude"]),
            "injured": int(row["number_of_pedestrians_injured"]), "killed": int(row["number_of_pedestrians_killed"]),
            "place": " & ".join(streets) if streets else row.get("off_street_name", "").strip().title()}


def since(months, today):
    """ISO date `months` average months before today."""
    return (today - datetime.timedelta(days=round(months * DAYS_PER_MONTH))).isoformat()


def recent(today):
    """
    Every located crash that hurt or killed a pedestrian in the MAX_MONTHS before today, citywide. Downloaded once a day;
    the copies of earlier days are deleted from the cache.
    :param today: datetime.date. the day the history ends
    :return: list of dict. crashes, as from toCrash
    """
    return db.dailyGet("crashes", today, URL,
                       params = {"$select": ", ".join(FIELDS),
                                 "$where": "(number_of_pedestrians_injured > 0 OR number_of_pedestrians_killed > 0)"
                                           f" AND latitude > 40 AND crash_date >= '{since(MAX_MONTHS, today)}'",  # 0: unlocated
                                 "$limit": LIMIT},
                       parse = lambda content: [toCrash(r) for r in json.loads(content)],
                       )


def places(crashes, months, today, area=None):
    """
    Group the crashes of the last `months` months, citywide or inside an area, by place (lat/lon rounded to PLACE_DIGITS).
    :param crashes: list of dict. crashes, as from recent
    :param months: int. months of history to count
    :param today: datetime.date. the day the history ends
    :param area: shapely geometry or None. lat/lon area to keep crashes in; None keeps the whole city
    :return: list of dict. lat, lon, place (the first crash's), crashes, injured, killed and last (newest date) per place
    """
    start = since(months, today)
    kept = [c for c in crashes if c["date"] >= start]
    if area is not None:
        kept = [c for c, isInside in zip(kept, shapely.contains_xy(area, [c["lon"] for c in kept], [c["lat"] for c in kept]))
                if isInside]
    answer = {}  # rounded (lat, lon) -> place
    for c in kept:
        key = (round(c["lat"], PLACE_DIGITS), round(c["lon"], PLACE_DIGITS))
        place = answer.setdefault(key, {"lat": key[0], "lon": key[1], "place": c["place"], "crashes": 0, "injured": 0,
                                        "killed": 0, "last": c["date"]})
        place["crashes"] += 1
        place["injured"] += c["injured"]
        place["killed"] += c["killed"]
        place["last"] = max(place["last"], c["date"])
    return list(answer.values())


def most(places):
    """The most crashes at any one of the places (as from places), at least 1: the top of a colour scale."""
    return max((p["crashes"] for p in places), default=1)
