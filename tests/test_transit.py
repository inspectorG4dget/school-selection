"""Unit tests for transit, on a few real MTA routes cut from the live feeds once and kept in DataFiles/testData/ for good."""
import csv
import io
import os
import zipfile

import pytest
import requests
import shapely.geometry

import db
import geometry
import transit

TEST_DATA = os.path.join(os.path.dirname(db.DBPATH), "testData")  # never cleared by the app's Refresh button
SAMPLE = {"gtfs_subway": {"A", "G"}, "gtfs_busco": {"Q06", "QM21"}}  # feed -> route ids kept (Q06 is the Q6 local bus)
NYC = shapely.geometry.box(-74.3, 40.45, -73.65, 40.95)  # lon/lat box around the five boroughs
FAR_AWAY = (40.5, -74.25)  # southern Staten Island, nowhere near the sampled routes


def trimFeed(content, routeIds):
    """
    Cut a GTFS zip down to the given routes: one trip per shape (the trip parseFeed would pick), its stop times, those
    shapes, and the stops they call at (with their parent stations).
    :param content: bytes. the full GTFS zip
    :param routeIds: set of str. route ids to keep
    :return: bytes. the trimmed GTFS zip
    """
    with zipfile.ZipFile(io.BytesIO(content)) as feed:
        tables = {name: list(transit.readTable(feed, name)) for name in ["routes", "trips", "stop_times", "shapes", "stops"]}
    trips = {}  # shape id -> first trip along it
    for t in tables["trips"]:
        if t["route_id"] in routeIds:
            trips.setdefault(t["shape_id"], t)
    tripIds = {t["trip_id"] for t in trips.values()}
    stopIds = {s["stop_id"] for s in tables["stop_times"] if s["trip_id"] in tripIds}
    stopIds |= {s["parent_station"] for s in tables["stops"] if s["stop_id"] in stopIds and s.get("parent_station")}
    kept = {"routes": [r for r in tables["routes"] if r["route_id"] in routeIds], "trips": list(trips.values()),
            "stop_times": [s for s in tables["stop_times"] if s["trip_id"] in tripIds],
            "shapes": [p for p in tables["shapes"] if p["shape_id"] in trips],
            "stops": [s for s in tables["stops"] if s["stop_id"] in stopIds]}
    outfile = io.BytesIO()
    with zipfile.ZipFile(outfile, "w", zipfile.ZIP_DEFLATED) as trimmed:
        for name, rows in kept.items():
            text = io.StringIO()
            writer = csv.DictWriter(text, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
            trimmed.writestr(f"{name}.txt", text.getvalue())
    return outfile.getvalue()


def sampleFeed(name):
    """Bytes of the trimmed sample of one feed, downloading and trimming the real feed the first time only."""
    infilepath = os.path.join(TEST_DATA, f"{name}.zip")
    if not os.path.exists(infilepath):
        response = requests.get(f"{transit.URL}{name}.zip", headers=db.HEADERS, timeout=db.TIMEOUT)
        response.raise_for_status()
        os.makedirs(TEST_DATA, exist_ok=True)
        with open(infilepath, "wb") as outfile:
            outfile.write(trimFeed(response.content, SAMPLE[name]))
    with open(infilepath, "rb") as infile:
        return infile.read()


@pytest.fixture(scope="module")
def parsed():
    """The parsed sample feeds, by feed name."""
    return {name: transit.parseFeed(sampleFeed(name), "subway" if name == "gtfs_subway" else "bus") for name in SAMPLE}


@pytest.fixture(scope="module")
def network(parsed):
    """The sample feeds merged into one network, as the app sees it."""
    return transit.merge(parsed.values())


def testMeters():
    """A hundredth of a degree of latitude is about 1.1 km; of longitude at NYC, about 0.84 km."""
    assert geometry.meters(40.7, -74, 40.71, -74) == pytest.approx(1110, rel=0.01)
    assert geometry.meters(40.7, -74, 40.7, -73.99) == pytest.approx(841, rel=0.01)


def testParseSubway(parsed):
    """Subway routes keep their official colour, their paths lie in NYC, and platforms are folded into stations."""
    routes, stops = parsed["gtfs_subway"]["routes"], parsed["gtfs_subway"]["stops"]
    assert set(routes) == {"A", "G"}
    assert routes["A"]["color"] == [0, 98, 207] and routes["A"]["mode"] == "subway" and not routes["A"]["express"]
    assert all(NYC.contains(shapely.geometry.Point(xy)) for r in routes.values() for p in r["paths"] for xy in p)
    with zipfile.ZipFile(io.BytesIO(sampleFeed("gtfs_subway"))) as feed:
        stations = {s["stop_id"] for s in transit.readTable(feed, "stops") if s["location_type"] == "1"}
    assert set(stops) <= stations and set(routes["G"]["stops"]) <= stations
    assert any(s["name"] == "Court Sq" for s in stops.values())  # the G's Queens terminal


def testParseBus(parsed):
    """Express buses are recognised by name; locals are not."""
    routes = parsed["gtfs_busco"]["routes"]
    assert routes["QM21"]["express"] and not routes["Q06"]["express"]
    assert routes["Q06"]["name"] == "Q6" and routes["Q06"]["stops"]


def testShownRoutesArea(network):
    """Only routes crossing the area are shown; an area away from every sampled route shows none."""
    home = network["stops"][network["routes"]["Q06"]["stops"][0]]
    area = shapely.geometry.Point(home["lon"], home["lat"]).buffer(0.002)  # ~200 m around a Q6 stop
    shown = transit.shownRoutes(network["routes"], network["stops"], area, (home["lat"], home["lon"]), [])
    assert "Q06" in shown and "G" not in shown and "QM21" not in shown
    farArea = shapely.geometry.Point(FAR_AWAY[1], FAR_AWAY[0]).buffer(0.002)
    assert transit.shownRoutes(network["routes"], network["stops"], farArea, FAR_AWAY, []) == {}


def testShownRoutesExpress(network):
    """An express bus is shown only when it stops within a walk of home and of some school on the map."""
    qm21 = [network["stops"][s] for s in network["routes"]["QM21"]["stops"]]
    home, school = (qm21[0]["lat"], qm21[0]["lon"]), (qm21[-1]["lat"], qm21[-1]["lon"])
    assert "QM21" in transit.shownRoutes(network["routes"], network["stops"], NYC, home, [FAR_AWAY, school])
    assert "QM21" not in transit.shownRoutes(network["routes"], network["stops"], NYC, home, [FAR_AWAY])
    assert "QM21" not in transit.shownRoutes(network["routes"], network["stops"], NYC, FAR_AWAY, [school])


def testNearestStops(network):
    """Each point gets at most two stops per mode, bus stops with distinct names, and the closest stop among them."""
    routes, stops = network["routes"], network["stops"]
    first = stops[routes["Q06"]["stops"][0]]
    nearest = transit.nearestStops(routes, stops, [(first["lat"], first["lon"])])
    byMode = {m: [s for s in nearest if stops[s]["mode"] == m] for m in ["subway", "bus"]}
    assert len(byMode["subway"]) == 2 and len(byMode["bus"]) == 2
    assert len({stops[s]["name"] for s in byMode["bus"]}) == 2
    assert first["name"] in {stops[s]["name"] for s in byMode["bus"]}
    assert all("Q06" in nearest[s] for s in byMode["bus"])  # the only sampled local bus, so it serves every bus stop
    assert len(transit.nearestStops(routes, stops, [(first["lat"], first["lon"]), FAR_AWAY])) <= 8  # two points, two modes


def testRoutesByStop(network):
    """Every stop of a route lists it, and nothing else does: the Q6 stops are the bus stops, the A and G ones the stations."""
    routes = network["routes"]
    served = transit.routesByStop(routes)
    assert set(served) == {s for r in routes.values() for s in r["stops"]}
    assert all(i in served[s] for i, r in routes.items() for s in r["stops"])
    assert sum(len(ids) for ids in served.values()) == sum(len(r["stops"]) for r in routes.values())
