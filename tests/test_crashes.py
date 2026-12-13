"""Unit tests for crashes, on real pedestrian-crash rows around Crown Heights fetched once and kept in DataFiles/testData/."""
import datetime
import json
import os
import types

import pytest
import requests
import shapely.geometry

import crashes
import db

TEST_DATA = os.path.join(os.path.dirname(db.DBPATH), "testData")
BOX = (-73.96, 40.66, -73.92, 40.68)  # lon/lat box around Crown Heights, Brooklyn
TODAY = datetime.date(2025, 7, 1)  # the sample holds the six months before this day


def sampleRows(tmp_path_factory):
    """Raw rows of the pedestrian crashes inside BOX in the six months before TODAY; also used by test_app."""
    infilepath = os.path.join(TEST_DATA, "pedestrian-crashes.json")
    if not os.path.exists(infilepath):
        realDb, db.DBPATH = db.DBPATH, str(tmp_path_factory.mktemp("crashes") / "fetch.db")  # retrying fetch, rows kept as-is
        rows = db.cachedGet("sample", crashes.URL,
                            params = {"$select": ", ".join(crashes.FIELDS),
                                      "$where": "(number_of_pedestrians_injured > 0 OR number_of_pedestrians_killed > 0)"
                                                f" AND within_box(location, {BOX[3]}, {BOX[0]}, {BOX[1]}, {BOX[2]})"
                                                f" AND crash_date >= '{crashes.since(6, TODAY)}' AND crash_date < '{TODAY}'",
                                      "$limit": crashes.LIMIT},
                            )
        db.DBPATH = realDb
        os.makedirs(TEST_DATA, exist_ok=True)
        with open(infilepath, "w") as outfile:
            json.dump(rows, outfile)
    with open(infilepath) as infile:
        return json.load(infile)


@pytest.fixture(scope="module")
def sample(tmp_path_factory):
    """Raw rows of the pedestrian crashes, from sampleRows."""
    return sampleRows(tmp_path_factory)


def testToCrash(sample):
    """Rows become dated, located crashes with pedestrian counts and a readable place."""
    found = [crashes.toCrash(r) for r in sample]
    assert len(found) > 20 and all(c["injured"] + c["killed"] > 0 and c["date"] < TODAY.isoformat() for c in found)
    assert all(BOX[0] <= c["lon"] <= BOX[2] and BOX[1] <= c["lat"] <= BOX[3] for c in found)
    assert any(" & " in c["place"] for c in found)  # an intersection, cross streets joined
    address = {**sample[0], "on_street_name": "  ", "cross_street_name": "", "off_street_name": "1 MAIN ST"}  # no cross streets
    assert crashes.toCrash(address)["place"] == "1 Main St"


def testSince():
    """Months are counted back in average-length months."""
    assert crashes.since(12, TODAY) == "2024-07-01"
    assert crashes.since(1, TODAY) == "2025-06-01"  # 30 days


def testPlaces(sample):
    """Crashes are counted per place, only in the window and the area; totals add up."""
    found = [crashes.toCrash(r) for r in sample]
    box = shapely.geometry.box(*BOX)
    places = crashes.places(found, 6, TODAY, box)
    assert sum(p["crashes"] for p in places) == len(found)
    assert sum(p["injured"] for p in places) == sum(c["injured"] for c in found)
    assert len(places) < len(found)  # some places saw several crashes
    assert crashes.places(found, 6, TODAY) == places  # no area: every crash counts (the sample lies inside the box)
    recent = crashes.places(found, 2, TODAY, box)
    assert sum(p["crashes"] for p in recent) == sum(c["date"] >= crashes.since(2, TODAY) for c in found)
    assert all(p["last"] >= crashes.since(2, TODAY) for p in recent)
    west = shapely.geometry.box(BOX[0], BOX[1], (BOX[0] + BOX[2]) / 2, BOX[3])
    assert all(p["lon"] <= (BOX[0] + BOX[2]) / 2 + 1e-4 for p in crashes.places(found, 6, TODAY, west))


def testMost(sample):
    """The top of the colour scale is the most crashes at one place of the pool: the area's no higher than the city's."""
    found = [crashes.toCrash(r) for r in sample]
    city = crashes.places(found, 6, TODAY)
    west = crashes.places(found, 6, TODAY, shapely.geometry.box(BOX[0], BOX[1], (BOX[0] + BOX[2]) / 2, BOX[3]))
    assert crashes.most(city) == max(p["crashes"] for p in city) > 1
    assert crashes.most(west) == max(p["crashes"] for p in west) <= crashes.most(city)
    assert crashes.most([]) == 1  # no crash in the area


def testRecent(sample, monkeypatch, tmp_path):
    """One download a day, filtered to pedestrian crashes in MAX_MONTHS; an unchanged reply the next day adds no copy."""
    monkeypatch.setattr(db, "DBPATH", str(tmp_path / "test.db"))
    sent = []

    def fakeGet(_url, params=None, **_kwargs):
        """Record the query and answer with the sample rows."""
        sent.append(params)
        return types.SimpleNamespace(status_code=200, content=json.dumps(sample).encode(), raise_for_status=lambda: None)
    monkeypatch.setattr(requests, "get", fakeGet)
    today = datetime.date.today()  # copies are dated by the clock: another day's would be re-fetched on every call
    assert crashes.recent(today) == [crashes.toCrash(r) for r in sample]
    assert crashes.recent(today) and len(sent) == 1  # cached for the day
    assert f"crash_date >= '{crashes.since(crashes.MAX_MONTHS, today)}'" in sent[0]["$where"]
    crashes.recent(today + datetime.timedelta(days=1))
    assert len(sent) == 2 and db.execute("SELECT key FROM cache") == [("crashes",)]
