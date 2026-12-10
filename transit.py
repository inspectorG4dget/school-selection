"""MTA subway and bus routes from the MTA's static GTFS feeds: route paths, their stops, and the stops nearest a point."""
import csv
import io
import re
import zipfile

import shapely
import shapely.geometry

import db
import geometry

URL = "https://rrgtfsfeeds.s3.amazonaws.com/"  # the MTA's public GTFS downloads, no API key needed
FEEDS = {"subway": ["gtfs_subway"],  # mode -> feed names; the subway feed also carries the Staten Island Railway
         "bus": ["gtfs_b", "gtfs_bx", "gtfs_m", "gtfs_q", "gtfs_si", "gtfs_busco"]}  # one per borough, plus MTA Bus Co.
SHUTTLE_TYPE = "711"  # extended GTFS route type of the bus feeds' rail-replacement and special shuttles, left out
EXPRESS = re.compile(r"(BM|BxM|QM|SIM|X)\d")  # express-bus route names, e.g. BxM1, QM21, SIM4X, X27
SIMPLIFY = 0.00003  # degrees (~3 m) tolerance when simplifying route paths
WALK = 1200  # metres, a 15-minute walk: an express bus must stop this close to home and to a school
NEAREST = 2  # stops of each mode shown around home and around each school


def readTable(feed, name):
    """Rows of one GTFS table (e.g. trips) in an open feed zip, as dicts keyed by its header (BOM-safe)."""
    return csv.DictReader(io.TextIOWrapper(feed.open(f"{name}.txt"), "utf-8-sig"))


def parseFeed(content, mode):
    """
    Reduce a GTFS zip to its routes, their simplified paths and their stops. Each distinct path (shape) of a route
    contributes the stops of one trip along it; subway platforms are folded into their station.
    :param content: bytes. the GTFS zip
    :param mode: str. "subway" or "bus", stored on every route and stop
    :return: dict with routes (route id -> name, longName, color, mode, express, paths as [[lon, lat], ...] lists, stop
             ids) and stops (stop id -> name, lat, lon, mode); routes without trips in this feed are dropped
    """
    with zipfile.ZipFile(io.BytesIO(content)) as feed:
        routes = {r["route_id"]: {"name": r["route_short_name"], "longName": r["route_long_name"], "mode": mode,
                                  "color": [int(r["route_color"][i:i + 2], 16) for i in (0, 2, 4)],  # hex -> RGB
                                  "express": EXPRESS.match(r["route_short_name"]) is not None}
                  for r in readTable(feed, "routes") if r["route_type"] != SHUTTLE_TYPE}
        shapeTrip, routeShapes = {}, {}  # shape id -> one trip along it; route id -> its shape ids
        for t in readTable(feed, "trips"):
            if t["route_id"] in routes:
                shapeTrip.setdefault(t["shape_id"], t["trip_id"])
                routeShapes.setdefault(t["route_id"], set()).add(t["shape_id"])
        tripStops, trips = {}, set(shapeTrip.values())  # representative trip id -> its stop ids
        for s in readTable(feed, "stop_times"):
            if s["trip_id"] in trips:
                tripStops.setdefault(s["trip_id"], set()).add(s["stop_id"])
        points = {}  # shape id -> [(sequence, lon, lat)]
        for p in readTable(feed, "shapes"):
            if p["shape_id"] in shapeTrip:
                points.setdefault(p["shape_id"], []).append((int(p["shape_pt_sequence"]), float(p["shape_pt_lon"]),
                                                             float(p["shape_pt_lat"])))
        stops = {s["stop_id"]: s for s in readTable(feed, "stops")}
    station = {i: s["parent_station"] if s.get("parent_station") else i for i, s in stops.items()}  # platform -> station
    answer = {"routes": {}, "stops": {}}
    for i, shapes in routeShapes.items():
        lines = [shapely.geometry.LineString([xy for _n, *xy in sorted(points[s])]) for s in shapes if len(points.get(s, [])) > 1]
        merged = shapely.line_merge(shapely.union_all(lines)).simplify(SIMPLIFY)  # overlapping variants are drawn once
        paths = [[list(xy) for xy in line.coords] for line in shapely.get_parts(merged)]
        routeStops = sorted({station[stop] for shape in shapes for stop in tripStops.get(shapeTrip[shape], ())})
        answer["routes"][i] = {**routes[i], "paths": paths, "stops": routeStops}
        answer["stops"] |= {s: {"name": stops[s]["stop_name"], "lat": float(stops[s]["stop_lat"]),
                                "lon": float(stops[s]["stop_lon"]), "mode": mode} for s in routeStops}
    return answer


def merge(parts):
    """
    Merge parsed feeds (from parseFeed) into one network; a route run from several feeds' depots gets the union of their
    paths and stops, and every route gains its shapely "shape".
    :param parts: iterable of dict. parsed feeds
    :return: dict with routes (route id -> route) and stops (stop id -> stop)
    """
    answer = {"routes": {}, "stops": {}}
    for part in parts:
        answer["stops"] |= part["stops"]
        for i, r in part["routes"].items():
            known = answer["routes"].setdefault(i, {**r, "paths": [], "stops": []})
            known["paths"] += r["paths"]
            known["stops"] += r["stops"]
    for r in answer["routes"].values():
        r["shape"] = shapely.geometry.MultiLineString(r["paths"])
    return answer


def network(mode):
    """Every route and stop of one mode (a key of FEEDS), merged across its feeds; each is downloaded and parsed once."""
    return merge(db.cachedGet(f"transit:{name}", f"{URL}{name}.zip", parse=lambda content: parseFeed(content, mode))
                 for name in FEEDS[mode])


def servesNear(route, stops, points, distance=WALK):
    """True if the route stops within distance metres of any of the (lat, lon) points."""
    return any(geometry.meters(lat, lon, stops[s]["lat"], stops[s]["lon"]) <= distance
               for s in route["stops"] for lat, lon in points)


def shownRoutes(routes, stops, area, home, schools):
    """
    Pick the routes to draw: every route crossing the area, except express buses, which must also stop within a WALK
    of home and of one of the schools (a direct ride between them).
    :param routes: dict. route id -> route, as from network
    :param stops: dict. stop id -> stop, as from network
    :param area: shapely geometry. the searched district, plus its neighbours when they are shown
    :param home: (float, float). the address's (lat, lon)
    :param schools: list of (float, float). (lat, lon) of each school on the map
    :return: dict. route id -> route, for the routes to draw
    """
    return {i: r for i, r in routes.items()
            if r["shape"].intersects(area)
            and (not r["express"] or servesNear(r, stops, [home]) and servesNear(r, stops, schools))}


def routesByStop(routes):
    """Stop id -> ids of the given routes (route id -> route, as from network) calling there."""
    answer = {}
    for i, r in routes.items():
        for s in r["stops"]:
            answer.setdefault(s, set()).add(i)
    return answer


def nearestStops(routes, stops, points, count=NEAREST):
    """
    The count closest stops of each mode to each point, among the stops of the given routes. Bus stops on opposite
    sides of a street share a name and count once (the nearer is kept); subway stations count by id.
    :param routes: dict. route id -> route, the routes drawn
    :param stops: dict. stop id -> stop
    :param points: list of (float, float). (lat, lon) of home and of each school
    :param count: int. stops per mode per point
    :return: dict. stop id -> ids of the given routes calling there, ordered by route name
    """
    served = routesByStop(routes)
    answer = {}
    for lat, lon in points:
        picked = {}  # (mode, bus stop name or station id) -> stop id, nearest first
        for _distance, s in sorted((geometry.meters(lat, lon, stops[s]["lat"], stops[s]["lon"]), s) for s in served):
            mode = stops[s]["mode"]
            key = (mode, stops[s]["name"] if mode == "bus" else s)
            if key in picked or sum(m == mode for m, _name in picked) >= count:
                continue
            picked[key] = s
        answer |= {s: sorted(served[s], key=lambda i: routes[i]["name"]) for s in picked.values()}
    return answer
