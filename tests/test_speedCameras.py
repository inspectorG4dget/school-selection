"""
Unit tests for speedCameras, on Staten Island's real FY2027 speed camera ticket counts and the real Socrata catalog reply,
fetched once and kept in DataFiles/testData/; Geoclient is stubbed.
"""
import datetime
import json
import os

import pytest

import db
import geometry
import speedCameras

TEST_DATA = os.path.join(os.path.dirname(db.DBPATH), "testData")
DATASET = {"id": "pvqr-7yc4", "fiscalYear": 2027, "updated": "2026-11-16T19:04:46.000Z"}  # FY2027, as of 2026-12
TODAY = datetime.date(2026, 12, 9)


def saved(name, fetch, tmp_path_factory):
    """JSON test data in TEST_DATA under name, fetched the first time only (through a throwaway cache, retrying 5xx)."""
    infilepath = os.path.join(TEST_DATA, name)
    if not os.path.exists(infilepath):
        realDb, db.DBPATH = db.DBPATH, str(tmp_path_factory.mktemp("speedCameras") / "fetch.db")
        rows = fetch()
        db.DBPATH = realDb
        os.makedirs(TEST_DATA, exist_ok=True)
        with open(infilepath, "w") as outfile:
            json.dump(rows, outfile)
    with open(infilepath) as infile:
        return json.load(infile)


def sampleTickets(tmp_path_factory):
    """Staten Island's grouped ticket rows (street_name, intersecting_street, n) in FY2027; also used by test_app."""
    return saved("speed-camera-tickets-ST.json",
                 lambda: [r for p in speedCameras.periods(DATASET, TODAY) for r in speedCameras.tickets(DATASET, "ST", p)],
                 tmp_path_factory,
                 )


@pytest.fixture(scope="module")
def sample(tmp_path_factory):
    """Staten Island's grouped ticket rows, from sampleTickets."""
    return sampleTickets(tmp_path_factory)


@pytest.fixture(scope="module")
def catalog(tmp_path_factory):
    """Socrata's catalog reply for the parking violation datasets."""
    return saved("socrata-catalog-parking.json",
                 lambda: db.cachedGet("catalog", speedCameras.CATALOG_URL,
                                      params = {"domains": "data.cityofnewyork.us", "q": speedCameras.TITLE.format(""),
                                                "limit": 100},
                                      ),
                 tmp_path_factory,
                 )


def testFiscalYear():
    """Fiscal years run July to June and are named by the year they end."""
    assert speedCameras.fiscalYear(datetime.date(2026, 12, 9)) == 2027
    assert speedCameras.fiscalYear(datetime.date(2026, 6, 30)) == 2026
    assert speedCameras.fiscalYear(datetime.date(2026, 7, 1)) == 2027


def testPeriods():
    """Months from July to the current one, with open ends before (late-filed tickets) and after; a past year stops at June."""
    assert speedCameras.periods(DATASET, TODAY) == [[None, "2026-07-01"], ["2026-07-01", "2026-08-01"],
                                                    ["2026-08-01", "2026-09-01"], ["2026-09-01", "2026-10-01"],
                                                    ["2026-10-01", "2026-11-01"], ["2026-11-01", "2026-12-01"],
                                                    ["2026-12-01", None]]
    assert speedCameras.periods(DATASET, datetime.date(2026, 7, 3)) == [[None, "2026-07-01"], ["2026-07-01", None]]
    late = speedCameras.periods(DATASET, datetime.date(2027, 9, 1))  # last year's data, while FY2028's isn't published
    assert len(late) == 13 and late[-2:] == [["2027-05-01", "2027-06-01"], ["2027-06-01", None]]


def testDataset(monkeypatch, catalog):
    """The current fiscal year's dataset is picked, or last year's while the new one isn't published."""
    monkeypatch.setattr(db, "dailyGet", lambda *_args, **_kwargs: catalog)
    current = speedCameras.dataset(datetime.date(2026, 12, 9))
    assert current["id"] == "pvqr-7yc4" and current["fiscalYear"] == 2027 and current["updated"] >= "2026-11"
    assert speedCameras.dataset(datetime.date(2027, 7, 2))["fiscalYear"] == 2027  # FY2028 not in the saved catalog


def testTexts(sample):
    """A text cut across the two fields is joined mid-word or at a dropped space, the likelier first; short ones once."""
    assert speedCameras.texts({"street_name": "SB DITMARS BLVD @ 27", "intersecting_street": "TH AVE"}) == [
        "SB DITMARS BLVD @ 27TH AVE", "SB DITMARS BLVD @ 27 TH AVE"]
    assert speedCameras.texts({"street_name": "NB 3RD AVE @ E 109TH", "intersecting_street": "ST"}) == [
        "NB 3RD AVE @ E 109TH ST", "NB 3RD AVE @ E 109THST"]
    assert speedCameras.texts({"street_name": "NB 4TH AVE @ 5TH ST"}) == ["NB 4TH AVE @ 5TH ST"]  # no second field
    assert speedCameras.texts({"street_name": "SB BAYCHESTER AVE @", "intersecting_street": "CRAWFORD AVE"}) == [
        "SB BAYCHESTER AVE @ CRAWFORD AVE"]  # 19 characters: the space at the cut was stripped
    assert all(1 <= len(speedCameras.texts(r)) <= 2 for r in sample)


def testParse(sample):
    """Direction, intersections and blocks are read; dots and stray spaces are cleaned; other texts are rejected."""
    assert speedCameras.parse("WB N. CONDUIT AVE @ 143RD RD") == {"direction": "W", "streets": ["N CONDUIT AVE", "143RD RD"]}
    assert speedCameras.parse("NB WINCHESTER BLVD @87TH AVE") == {"direction": "N", "streets": ["WINCHESTER BLVD", "87TH AVE"]}
    block = {"direction": "E", "streets": ["VOORHIES AVE", "E 27TH ST", "BROWN ST"]}
    assert speedCameras.parse("EB VOORHIES AVE. E 27TH ST - BROWN ST") == block
    cut = speedCameras.parse("EB E. GUN HILL RD. KNAPP ST - EASTCHESTE")  # the last ". " splits; the name is cut short
    assert cut["streets"] == ["E GUN HILL RD", "KNAPP ST", "EASTCHESTE"]
    assert speedCameras.parse("NB VETERANS ROAD EAST. SALAMANDER COURT")["streets"] == ["VETERANS ROAD EAST", "SALAMANDER COURT"]
    assert speedCameras.parse("NEB FOO ST @ BAR AVE")["direction"] == "NE"
    assert speedCameras.parse("BROADWAY @ W 99TH ST") == {"direction": None, "streets": ["BROADWAY", "W 99TH ST"]}
    assert speedCameras.parse("PELHAM BAY PARK PARKING LOT") is None
    places = speedCameras.locations(sample)
    distinct = {(r["street_name"], r.get("intersecting_street", "")) for r in sample}  # a camera has a row in each period
    assert len(places) >= 0.98 * len(distinct) and sum(p["tickets"] for p in places) > 100_000  # nearly every text readable
    twice = speedCameras.locations(sample + sample)  # the same texts in two periods: one place each, tickets added up
    assert [p["tickets"] for p in twice] == [2 * p["tickets"] for p in places]
    assert all(p["parsed"][0] is None or p["parsed"][0]["direction"] in speedCameras.BEARINGS for p in places)


def testLocate(monkeypatch):
    """An intersection is placed at its point, a block at its ends' midpoint (or the one end found); else the next text."""
    known = {("CLOVE RD", "NIAGARA ST"): {"lat": 40.6, "lon": -74.1}, ("AVE L", "E 53RD ST"): {"lat": 40.62, "lon": -73.92},
             ("AVE L", "E 56TH ST"): {"lat": 40.64, "lon": -73.90},
             ("E 233RD ST", "MONTICELLO AVE"): {"lat": 40.89, "lon": -73.86}}
    monkeypatch.setattr(speedCameras, "intersection", lambda one, two, _county: known.get((one, two)))
    place = speedCameras.locations([{"street_name": "SB CLOVE RD @ NIAGAR", "intersecting_street": "A ST", "n": "8444"}])[0]
    assert speedCameras.locate(place, "ST") == {"name": "Clove Rd & Niagara St", "direction": "S", "tickets": 8444,
                                                "lat": 40.6, "lon": -74.1}
    block = speedCameras.locate({"parsed": [speedCameras.parse("EB AVE L. E 53RD ST - E 56TH ST")],
                                 "tickets": 40}, "BK")
    assert block["name"] == "Ave L between E 53rd St & E 56th St" and block["lat"] == pytest.approx(40.63)
    cut = speedCameras.locate({"parsed": [speedCameras.parse("EB AVE L. E 53RD ST - E 5")], "tickets": 1}, "BK")
    assert (cut["lat"], cut["lon"]) == (40.62, -73.92)  # the cut-short end isn't found
    spaced = speedCameras.locations([{"street_name": "WB E 233RD ST @ MONT", "intersecting_street": "ICELLO AVE", "n": "452"},
                                     {"street_name": "WB E 233RD ST @ MONT", "intersecting_street": "I CELLO AVE", "n": "1"}])
    assert speedCameras.locate(spaced[0], "BX")["lat"] == 40.89
    assert speedCameras.locate(spaced[1], "BX") is None  # neither join names a known street


def testMerge():
    """Variants at one point facing one way merge; opposite cameras stay apart, each turned and moved to its own kerb."""
    point = {"lat": 40.6, "lon": -74.1}
    merged = speedCameras.merge([{**point, "name": "Clove Rd & Niagara St", "direction": "S", "tickets": 100},
                                 {**point, "name": "Clove Rd & Niagra St", "direction": "S", "tickets": 5},
                                 {**point, "name": "Clove Rd & Niagara St", "direction": "N", "tickets": 50},
                                 {**point, "name": "Clove Rd & Niagara St", "direction": None, "tickets": 1}])
    assert [(c["direction"], c["tickets"], c["name"]) for c in merged] == [("S", 105, "Clove Rd & Niagara St"),
                                                                           ("N", 50, "Clove Rd & Niagara St"),
                                                                           (None, 1, "Clove Rd & Niagara St")]
    south, north, unknown = merged
    assert (south["angle"], north["angle"], unknown["angle"]) == (0, 180, 0)  # lenses face the oncoming traffic
    assert south["lon"] < point["lon"] < north["lon"]  # southbound traffic keeps to the west kerb, northbound to the east
    moved = geometry.meters(point["lat"], point["lon"], south["lat"], south["lon"])
    assert moved == pytest.approx(speedCameras.KERB_OFFSET, 0.01)
    assert (unknown["lat"], unknown["lon"]) == (point["lat"], point["lon"])
    east, west = speedCameras.merge([{**point, "name": "A", "direction": d, "tickets": n} for d, n in (("E", 2), ("W", 1))])
    assert (east["angle"], west["angle"]) == (90, 270) and east["lat"] < point["lat"] < west["lat"]


def testIntersection(monkeypatch):
    """A found crossing is returned; streets crossing twice are placed between their N and S crossings; others are None."""
    replies = {"geoclient:ST:CLOVE RD:NIAGARA ST": {"lat": 40.6, "lon": -74.1},
               "geoclient:ST:STEUBEN ST:RADCLIFF RD": {"message": "STREETS INTERSECT TWICE- FT BETWEEN INTERSECTIONS."},
               "geoclient:ST:STEUBEN ST:RADCLIFF RD:N": {"lat": 40.5999, "lon": -74.0771},
               "geoclient:ST:STEUBEN ST:RADCLIFF RD:S": {"lat": 40.5996, "lon": -74.0773},
               "geoclient:ST:VICTORY BLVD:CEBRA PL": {"message": "'CEBRA PL' NOT RECOGNIZED."}}
    monkeypatch.setattr(db, "cachedGet", lambda key, *_args, **_kwargs: replies[key])
    assert speedCameras.intersection("CLOVE RD", "NIAGARA ST", "ST") == {"lat": 40.6, "lon": -74.1}
    twice = speedCameras.intersection("STEUBEN ST", "RADCLIFF RD", "ST")
    assert twice == pytest.approx({"lat": 40.59975, "lon": -74.0772})
    assert speedCameras.intersection("VICTORY BLVD", "CEBRA PL", "ST") is None


def testToPoint():
    """Geoclient's reply is cut to the point, or to the reason it wasn't placed."""
    found = speedCameras.toPoint(b'{"intersection": {"latitude": 40.6, "longitude": -74.1, "xCoordinate": "0962341"}}')
    assert found == {"lat": 40.6, "lon": -74.1}
    assert speedCameras.toPoint(b'{"intersection": {"message": "NOT RECOGNIZED"}}') == {"message": "NOT RECOGNIZED"}
