"""Unit tests for crime, on real NYPD complaint counts around Crown Heights fetched once and kept in DataFiles/testData/."""
import datetime
import json
import os
import types

import pytest
import requests

import crime
import db
import geometry

TEST_DATA = os.path.join(os.path.dirname(db.DBPATH), "testData")
BOX = (-73.96, 40.66, -73.92, 40.68)  # lon/lat box around Crown Heights, Brooklyn
CENTRE = (40.6688, -73.9396)  # 280 Albany Ave, inside BOX with more than crime.RADIUS to spare on every side


def sampleRows(tmp_path_factory):
    """Grouped rows (latitude, longitude, law_cat_cd, n) of this year's felonies and misdemeanors inside BOX; for test_app too."""
    infilepath = os.path.join(TEST_DATA, "nypd-complaints.json")
    if not os.path.exists(infilepath):
        realDb, db.DBPATH = db.DBPATH, str(tmp_path_factory.mktemp("crime") / "fetch.db")  # retrying fetch, rows kept as-is
        rows = db.cachedGet("sample", crime.URL,
                            params = {"$select": "latitude, longitude, law_cat_cd, count(*) AS n",
                                      "$where": "law_cat_cd IN ('FELONY', 'MISDEMEANOR')"
                                                f" AND within_box(lat_lon, {BOX[3]}, {BOX[0]}, {BOX[1]}, {BOX[2]})",
                                      "$group": "latitude, longitude, law_cat_cd",
                                      "$limit": crime.LIMIT},
                            )
        db.DBPATH = realDb
        os.makedirs(TEST_DATA, exist_ok=True)
        with open(infilepath, "w") as outfile:
            json.dump(rows, outfile)
    with open(infilepath) as infile:
        return json.load(infile)


@pytest.fixture(scope="module")
def sample(tmp_path_factory):
    """Grouped rows (latitude, longitude, law_cat_cd, n) of this year's felonies and misdemeanors, from sampleRows."""
    return sampleRows(tmp_path_factory)


def testToPoints(sample):
    """A location's felony and misdemeanor rows merge into one entry; no complaint is lost or miscounted."""
    locations = crime.toPoints(sample)
    assert len(locations) == len({(r["latitude"], r["longitude"]) for r in sample}) < len(sample)  # some places have both
    for i, category in enumerate(crime.CATEGORIES):
        assert sum(p[2 + i] for p in locations) == sum(int(r["n"]) for r in sample if r["law_cat_cd"] == category) > 0


def testNearby(sample):
    """The counts within a radius match a brute-force sum over every location; a wider radius never counts fewer."""
    locations = crime.toPoints(sample)
    tree = crime.index(locations)
    for radius in [100, crime.RADIUS]:
        within = [p for p in locations if geometry.meters(*CENTRE, p[0], p[1]) <= radius]
        assert crime.nearby(locations, tree, *CENTRE, radius) == [sum(p[2] for p in within), sum(p[3] for p in within)]
    small, large = crime.nearby(locations, tree, *CENTRE, 100), crime.nearby(locations, tree, *CENTRE)
    assert all(s <= n for s, n in zip(small, large)) and large[0] > 0
    assert crime.nearby(locations, tree, 40.5, -74.25) == [0, 0]  # southern Staten Island, far from the sample


def testMost(sample):
    """The top of the bar scale is the most of each category over the given points, at least 1 each."""
    locations = crime.toPoints(sample)
    tree = crime.index(locations)
    counts = [crime.nearby(locations, tree, lat, lon) for lat, lon in [CENTRE, (40.665, -73.95), (40.675, -73.93)]]
    assert crime.most(counts) == [max(c[0] for c in counts), max(c[1] for c in counts)] and crime.most(counts)[0] > 1
    assert crime.most(counts[:1]) == counts[0]  # a smaller pool: its own most
    assert crime.most([]) == crime.most([[0, 0]]) == [1, 1]  # no school, or no crime near any: no division by zero


def testReportDates(monkeypatch, tmp_path):
    """The report-date range comes back as ISO dates, fetched once a day."""
    monkeypatch.setattr(db, "DBPATH", str(tmp_path / "test.db"))
    sent = []

    def fakeGet(_url, params=None, **_kwargs):
        """Record the query and answer as the API does."""
        sent.append(params)
        body = [{"first": "2026-01-01T00:00:00.000", "last": "2026-09-30T00:00:00.000"}]
        return types.SimpleNamespace(status_code = 200,
                                     json = lambda: body,
                                     raise_for_status = lambda: None,
                                     )
    monkeypatch.setattr(requests, "get", fakeGet)
    today = datetime.date.today()  # copies are dated by the clock: another day's would be re-fetched on every call
    assert crime.reportDates(today) == ("2026-01-01", "2026-09-30") == crime.reportDates(today)
    assert len(sent) == 1 and "max(rpt_dt)" in sent[0]["$select"]
