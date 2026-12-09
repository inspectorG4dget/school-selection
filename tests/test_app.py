"""
App tests for the speed camera and police layers: the real app run by Streamlit's AppTest on a throwaway cache, with Staten
Island's real ticket counts and the real NYPD precinct page and boundaries (all from DataFiles/testData/); Geoclient,
GeoSearch and the school data are stubbed, so no schools are drawn and only the district boundaries are downloaded.
"""
import contextlib
import hashlib
import json
import os
import sqlite3

import pytest
import requests
import shapely.geometry
import streamlit.testing.v1

import classSize
import constituents
import crime
import db
import geometry
import police
import schoolSearch
import snapshot
import speedCameras
import test_police
import test_speedCameras

APP = f"{__file__.rsplit('/tests/', 1)[0]}/app.py"
DATASET = {"id": "testDataset", "fiscalYear": 2027, "updated": "test"}  # not the real id: no clash with real cache keys
HOME = {"lat": 40.6424, "lon": -74.0766, "label": "10 RICHMOND TERRACE, Staten Island"}  # St. George, school district 31
ISLAND = (40.56, 40.63, -74.18, -74.08)  # lat/lon box inside Staten Island where the stub places cameras


def stubIntersection(one, two, _county):
    """A fake Geoclient: a point inside ISLAND chosen by a hash of the streets; one intersection in ten isn't found."""
    h = int(hashlib.md5(f"{one}&{two}".encode()).hexdigest(), 16)
    if not h % 10:
        return None
    return {"lat": ISLAND[0] + (ISLAND[1] - ISLAND[0]) * (h % 1000) / 1000,
            "lon": ISLAND[2] + (ISLAND[3] - ISLAND[2]) * (h // 1000 % 1000) / 1000}


@pytest.fixture
def run(monkeypatch, tmp_path, tmp_path_factory):
    """
    Set up a throwaway cache and the stubs (both undone after the test), and return a function that searches HOME with
    the given session state.
    :param monkeypatch: pytest fixture. undoes the stubs after the test
    :param tmp_path: pathlib.Path. folder of the throwaway cache
    :param tmp_path_factory: pytest fixture. for the first download of the ticket sample
    :return: function(key=True, **state) -> (AppTest, list of str). the finished app, and the boroughs whose tickets were
             asked for
    """
    realDb = db.DBPATH
    monkeypatch.setattr(db, "DBPATH", str(tmp_path / "app.db"))
    db.connect().close()
    if os.path.exists(realDb):  # reuse the district and zone polygons already downloaded; CI downloads them once per test
        with contextlib.closing(sqlite3.connect(db.DBPATH)) as conn, conn:
            conn.execute("ATTACH DATABASE ? AS real", (realDb,))
            conn.execute("INSERT INTO cache SELECT * FROM real.cache WHERE key LIKE 'polygons:%'")
    db.put("police:precincts", test_police.samplePage())
    db.put("police:boundaries", test_police.sampleBoundaries())
    sample = test_speedCameras.sampleTickets(tmp_path_factory)  # before tickets is stubbed: fetched the first time only
    inside = {n: s.representative_point() for n, s in police.boundaries().items()}  # station houses inside their precincts
    asked = []  # boroughs whose tickets were downloaded
    monkeypatch.setattr(police, "locate", lambda p: {**p, "lat": inside[police.number(p)].y, "lon": inside[police.number(p)].x})
    monkeypatch.setattr(schoolSearch, "schools", lambda: [])  # no schools: no Snapshots to fetch
    monkeypatch.setattr(snapshot, "latestYear", lambda: 2025)
    monkeypatch.setattr(classSize, "latest", lambda _today: None)
    monkeypatch.setattr(constituents, "latest", lambda _today: None)
    monkeypatch.setattr(crime, "reportDates", lambda _today: ("2026-01-01", "2026-09-30"))  # the sidebar's crime help text
    monkeypatch.setattr(speedCameras, "dataset", lambda _today: DATASET)
    monkeypatch.setattr(speedCameras, "intersection", stubIntersection)

    def tickets(_data, county, period):
        """Staten Island's sample as its first period's tickets; no tickets anywhere else."""
        asked.append(county)
        return sample if county == "ST" and period[0] is None else []
    monkeypatch.setattr(speedCameras, "tickets", tickets)

    def search(key=True, **state):
        """Search HOME with the key set or not and the given session state (e.g. showSpeedCameras=True)."""
        if key:
            monkeypatch.setenv(speedCameras.KEY_VARIABLE, "stub")
        else:
            monkeypatch.delenv(speedCameras.KEY_VARIABLE, raising=False)
        app = streamlit.testing.v1.AppTest.from_file(APP, default_timeout=600)
        app.run()
        app.session_state["addressSearch"]["result"] = HOME  # the searchbox can't be typed into here
        for name, value in state.items():
            app.session_state[name] = value
        app.run()
        assert not app.exception
        return app, asked

    return search


def district31():
    """School district 31 (all of Staten Island), the searched area, as one lat/lon shape."""
    return shapely.union_all(geometry.toShapes([f for f in schoolSearch.polygons("district")
                                                if int(f["properties"]["SCHOOLDIST"]) == 31]))


def layer(app, name):
    """Data of one map layer, by id; [] when the map has no such layer."""
    layers = json.loads(app.get("deck_gl_json_chart")[0].proto.json)["layers"]
    return next((found["data"] for found in layers if found["id"] == name), [])


def testNeedsKey(run):
    """Without a Geoclient key both speed camera toggles are greyed out and no camera is drawn, whatever their stored value."""
    app, asked = run(key=False, showSpeedCameras=True, speedCameraCitywide=True)
    assert app.toggle(key="showSpeedCameras").disabled and app.toggle(key="speedCameraCitywide").disabled
    assert not layer(app, "speedCameras") and not asked


def testBoroughCameras(run):
    """The area's borough is built after the page is drawn, then shown: each camera's traffic, tickets and rank in the borough."""
    app, asked = run(showSpeedCameras=True)
    assert not app.toggle(key="speedCameraCitywide").disabled and set(asked) == {"ST"}
    cameras = layer(app, "speedCameras")
    built = db.get(f"speedCameras:ST:{speedCameras.version(DATASET)}")
    island = district31()
    assert [c["name"] for c in cameras] == [c["name"] for c in built
                                            if island.contains(shapely.geometry.Point(c["lon"], c["lat"]))]
    assert len(built) > len(cameras) > 100  # the stub puts a few just outside the district, off the shore
    assert not db.execute("SELECT key FROM cache WHERE key LIKE 'speedCameraTickets:%'")  # dropped once the cameras are built
    most = max(c["tickets"] for c in built)
    for c in cameras:
        traffic, tickets, rank = c["body"].split("\n")
        assert traffic == (f"{speedCameras.DIRECTION_NAMES[c['direction']]} traffic" if c["direction"] is not None
                           else "Traffic direction not recorded")
        assert tickets == f"{c['tickets']:,} speeding tickets in FY2027 (since 1 Jul 2026)"
        assert rank.endswith(f" busiest of {len(built):,} cameras in Staten Island")
        assert rank.startswith("1st ") == (c["tickets"] == most)
    assert any(f"busiest camera in Staten Island: {most:,}" in c.value for c in app.caption)


def testCitywideCameras(run):
    """Compared citywide, every borough is built and the colour scale and ranks are the city's."""
    app, asked = run(showSpeedCameras=True, speedCameraCitywide=True)
    assert set(asked) == set(speedCameras.BOROUGHS)
    assert all(c["body"].endswith(" cameras in the city") for c in layer(app, "speedCameras"))
    assert any("busiest camera in the city" in c.value for c in app.caption)


def testDownloadFails(run, monkeypatch):
    """When the tickets can't be downloaded the page is still drawn, the sidebar says why, and nothing is cached."""
    def fail(*_args):
        """A download that times out."""
        raise requests.ReadTimeout("read timed out")
    monkeypatch.setattr(speedCameras, "tickets", fail)
    app, _asked = run(showSpeedCameras=True, showPolice=True)
    assert layer(app, "police") and not layer(app, "speedCameras")  # the map is drawn without the cameras
    assert any("Loading speed cameras" in c.value for c in app.caption)
    assert any("Couldn't load speed camera data" in w.value for w in app.sidebar.warning)
    assert db.get(f"speedCameras:ST:{speedCameras.version(DATASET)}") is None


def testPolice(run):
    """Only the station houses of precincts overlapping the area are drawn, plus the one nearest the address."""
    app, _asked = run(showPolice=True)
    expected = police.nearby([police.locate(p) for p in police.precincts()], police.boundaries(), district31(), HOME["lat"],
                             HOME["lon"])
    assert [p["name"] for p in layer(app, "police")] == [p["name"] for p in expected]
    assert {120, 121, 122, 123} <= {police.number(p) for p in expected}  # the island's four precincts
