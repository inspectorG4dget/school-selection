"""
App tests for the speed camera, police, crime and crash layers and the comparison pools: the real app run by Streamlit's
AppTest on a throwaway cache, with Staten Island's real ticket counts, the real NYPD precinct page and boundaries, and real
crimes and pedestrian crashes around Crown Heights (all from DataFiles/testData/); Geoclient, GeoSearch and the school data
are stubbed, so no schools are drawn and only the district boundaries are downloaded.
"""
import contextlib
import datetime
import hashlib
import json
import math
import os
import signal
import sqlite3
import subprocess
import sys
import threading

import pytest
import requests
import shapely.geometry
import streamlit
import streamlit.testing.v1

import classSize
import constituents
import crashes
import crime
import db
import geocode
import geometry
import police
import refresh
import schoolSearch
import snapshot
import speedCameras
import test_crashes
import test_crime
import test_police
import test_ranking
import test_speedCameras

APP = f"{__file__.rsplit('/tests/', 1)[0]}/app.py"
DATASET = {"id": "testDataset", "fiscalYear": 2027, "updated": "test"}  # not the real id: no clash with real cache keys
HOME = {"lat": 40.6424, "lon": -74.0766, "label": "10 RICHMOND TERRACE, Staten Island"}  # St. George, school district 31
TIER_LAT, TIER_LON = 40.6, -74.09  # east end of the row of schools placed on Staten Island for the Tier 1 tests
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
            if "fetchedAt" in {c[1] for c in conn.execute("PRAGMA real.table_info(cache)")}:  # not migrated yet: not reused
                conn.execute("INSERT INTO cache SELECT * FROM real.cache WHERE key LIKE 'polygons:%'")
    monkeypatch.setattr(refresh, "loop", lambda _after: None)  # the app's refresh thread ends at once, fetching nothing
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


def captions(app):
    """Every caption's text, joined: the keys under the map."""
    return "\n".join(c.value for c in app.caption)


def testCrimePools(run, monkeypatch, tmp_path_factory):
    """The crime pool toggle is greyed out while crimes are hidden; on, the key names the pool a full bar is the most of."""
    locations = crime.toPoints(test_crime.sampleRows(tmp_path_factory))
    monkeypatch.setattr(crime, "points", lambda _today: locations)
    app, _asked = run()
    assert app.toggle(key="crimeCitywide").disabled and app.toggle(key="crimeCitywide").value  # citywide by default
    app, _asked = run(showCrimes=True)
    assert not app.toggle(key="crimeCitywide").disabled
    assert "a full bar is the most near any school in the city" in captions(app)
    app, _asked = run(showCrimes=True, crimeCitywide=False)
    assert "a full bar is the most near any school on the map (1 felonies, 1 misdemeanors)" in captions(app)  # no school drawn


def testCrashPools(run, monkeypatch, tmp_path_factory):
    """The crash pool toggle is greyed out while crashes are hidden; on, the colour scale tops out at the pool's worst place."""
    found = [crashes.toCrash(r) for r in test_crashes.sampleRows(tmp_path_factory)]
    monkeypatch.setattr(crashes, "recent", lambda _today: found)
    city = crashes.most(crashes.places(found, crashes.MAX_MONTHS, datetime.date.today()))
    app, _asked = run()
    assert app.toggle(key="crashCitywide").disabled and app.toggle(key="crashCitywide").value  # citywide by default
    app, _asked = run(showCrashes=True, crashMonths=crashes.MAX_MONTHS)
    assert not app.toggle(key="crashCitywide").disabled
    assert f"(city's highest: {city})" in captions(app) and city > 1
    app, _asked = run(showCrashes=True, crashMonths=crashes.MAX_MONTHS, crashCitywide=False)
    assert "(area's highest: 1)" in captions(app)  # the Brooklyn sample has no crash on Staten Island


def testTierPools(run):
    """Tiers are the area's by default, with the usual key; ranked citywide, the key says so."""
    app, _asked = run()
    assert not app.toggle(key="tierCitywide").value and "Tier 7+" in captions(app)
    app, _asked = run(tierCitywide=True)
    assert "(tiers ranked citywide)" in captions(app) and "Tier 7+" not in captions(app)


def testCityRanking(run, monkeypatch, tmp_path_factory):
    """
    Ranked citywide over real Snapshots (of Brooklyn and Manhattan schools: none in the searched area), the ranking reports
    its progress without breaking its cache: the first run ranks the city and the second reuses it, and both draw the map.
    """
    data = {r["dbn"]: r["data"] for r in test_ranking.sampleSnapshots(tmp_path_factory)["reports"]}
    monkeypatch.setattr(schoolSearch, "schools", lambda: [{"locationCode": dbn[2:], "name": dbn, "type": "DOE",
                                                           "grades": "01,02,03,04,05", "x": -8230000, "y": 4965000}
                                                          for dbn in data])  # directory points in Brooklyn
    monkeypatch.setattr(snapshot, "latestYear", lambda: test_ranking.SAMPLE_YEAR)
    fetched = []
    monkeypatch.setattr(snapshot, "fetch", lambda _year, dbn, _reportType, **_kwargs: fetched.append(dbn) or data[dbn])
    streamlit.cache_data.clear()  # an earlier test's (empty) directory is cached for the whole process
    streamlit.cache_resource.clear()
    for _ in range(2):
        app, _asked = run(tierCitywide=True)
        assert app.get("deck_gl_json_chart") and "(tiers ranked citywide)" in captions(app)
    assert sorted(fetched) == sorted(data)  # fetched by the first run only: the second replays the cached ranking


@pytest.fixture
def tierRun(run, monkeypatch, tmp_path_factory):
    """
    run, with the 20 real elementary Snapshots of test_ranking's sample as schools of the searched area (around HOME,
    unlocated so their directory points are kept), ranked locally: 18 of them share Tier 1 with the default settings.
    :param run: pytest fixture. see run
    :param monkeypatch: pytest fixture. undoes the stubs after the test
    :param tmp_path_factory: pytest fixture. for the first download of the sample
    :return: function(wait=True, **state) -> AppTest. the finished search, its Tier 1 search's child process waited for
             unless wait is False
    """
    data = {r["dbn"]: r["data"] for r in test_ranking.sampleSnapshots(tmp_path_factory)["reports"]}
    y = schoolSearch.EARTH_RADIUS * math.log(math.tan(math.pi / 4 + math.radians(TIER_LAT) / 2))  # Web Mercator
    monkeypatch.setattr(schoolSearch, "schools",
                        lambda: [{"locationCode": dbn[2:], "name": dbn, "type": "DOE", "grades": "01,02,03,04,05",
                                  "primaryAddressLine": "", "boroughName": "", "zip": "",
                                  "x": schoolSearch.EARTH_RADIUS * math.radians(TIER_LON - 0.003 * k), "y": y}
                                 for k, dbn in enumerate(data)])  # a row of points across Staten Island
    monkeypatch.setattr(geocode, "geocode", lambda _address: None)  # schools stay at their directory points
    monkeypatch.setattr(snapshot, "latestYear", lambda: test_ranking.SAMPLE_YEAR)
    monkeypatch.setattr(snapshot, "fetch", lambda _year, dbn, _reportType, **_kwargs: data[dbn])
    streamlit.cache_data.clear()  # an earlier test's (empty) directory is cached for the whole process
    streamlit.cache_resource.clear()

    def search(wait=True, **state):
        """Search with the given session state, then (if wait) wait for the Tier 1 search the page started, if any."""
        app, _asked = run(**state)
        if wait and "tierSearch" in app.session_state:
            app.session_state["tierSearch"]["process"].wait(60)
        return app
    return search


def tierDialogText(app):
    """The Tier 1 suggestion's text, or None when it isn't shown."""
    return next((m.value for m in app.markdown if "That's a lot of top-tier schools" in m.value), None)


def testTierSuggestion(tierRun):
    """
    18 schools in Tier 1: the search runs in a child process and its suggestion, the first wider bucket with at most 5
    (as test_ranking.testSmallerTierWidensBucket), pops up on the next check; applying it sets the settings, re-ranks the
    whole page at once and confirms with a toast.
    """
    app = tierRun()
    assert app.session_state["suggestTiers"] and app.slider(key="tierTarget").value == 5
    assert tierDialogText(app) is None  # the search was still running when the page was drawn
    app.run()
    assert tierDialogText(app) == ("Tier 1 of Elementary has 18 schools. That's a lot of top-tier schools. Adjusting Bucket"
                                   " size 0 → 19, would reduce the number of top-tier schools to 5, bubbling up the best of"
                                   " the best.")
    next(b for b in app.button if b.label == "Apply").click().run()
    assert app.session_state["bucket"] == 19 and not app.session_state["byHeading"]
    assert "Ranking settings updated: Bucket size 19, averaging within headings off" in [t.value for t in app.toast]
    assert "Tier 1: 5 schools" in [e.label for e in app.expander]  # re-ranked at once: small enough, so no new search
    assert tierDialogText(app) is None and not app.exception
    app.run()
    assert tierDialogText(app) is None and not app.toast  # the confirmation is shown once


def testTierDeclined(tierRun):
    """A declined suggestion isn't searched or shown again for the same signature; a new target asks again."""
    app = tierRun()
    app.run()
    next(b for b in app.button if b.label == "No thanks").click().run()
    signature = app.session_state["tierSearch"]["signature"]
    assert signature in app.session_state["declinedTiers"] and tierDialogText(app) is None
    app.run()
    assert tierDialogText(app) is None and app.session_state["tierSearch"]["signature"] == signature
    app.slider(key="tierTarget").set_value(6).run()
    assert app.session_state["tierSearch"]["signature"] != signature  # a new search, for the new target
    app.session_state["tierSearch"]["process"].wait(60)
    app.run()
    assert "would reduce the number of top-tier schools to 6" in tierDialogText(app)


def testTierSuggestionsOff(tierRun):
    """With suggestions turned off there is no target slider, no search and no dialog."""
    app = tierRun(suggestTiers=False)
    assert not [s for s in app.slider if s.key == "tierTarget"] and "tierSearch" not in app.session_state
    app.run()
    assert tierDialogText(app) is None


def testTierSearchRestarts(tierRun):
    """Changing an input while a search runs kills that search (reaped, pipe closed) and starts one for the new signature."""
    app = tierRun(wait=False)
    stale = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], stdout=subprocess.PIPE)  # outlives the run
    app.session_state["tierSearch"] = {**app.session_state["tierSearch"], "process": stale, "done": False}
    signature = app.session_state["tierSearch"]["signature"]
    app.slider(key="tierTarget").set_value(6).run()
    assert stale.returncode == -signal.SIGTERM and stale.stdout.closed
    assert app.session_state["tierSearch"]["signature"] != signature and app.session_state["tierSearch"]["process"] is not stale
    app.session_state["tierSearch"]["process"].wait(60)


SORT_KEYS = ["school", "teachers", "enrollment", "classSize", "transit", "yellowBus", "police", "speedCameras", "crashes",
             "felonies", "misdemeanors"]  # the Sort Order cards, in their default order


def tierSizes(app):
    """The number of schools in each tier expander, best first."""
    return [int(e.label.split(": ")[1].split()[0]) for e in app.expander if e.label.startswith("Tier ")]


def testSortCards(tierRun):
    """
    The cards start in their default order with only School metrics checked, locked higher-is-better; ▲/▼ move a card,
    disabled at the ends; checking a card opens its direction (and, for counts, bucket) controls.
    """
    app = tierRun(suggestTiers=False)
    assert app.session_state["sortCards"] == SORT_KEYS
    assert app.checkbox(key="sortUse-school").value and app.checkbox(key="sortUse-school").disabled
    assert app.segmented_control(key="sortHigher-school").value and app.segmented_control(key="sortHigher-school").disabled
    assert app.button(key="sortUp-school").disabled and app.button(key="sortDown-misdemeanors").disabled
    assert [s.key for s in app.segmented_control] == ["sortHigher-school"]  # unchecked cards are collapsed
    app.button(key="sortDown-school").click().run()
    assert app.session_state["sortCards"][:2] == ["teachers", "school"] and not app.button(key="sortUp-school").disabled
    app.checkbox(key="sortUse-crashes").check().run()
    assert not app.segmented_control(key="sortHigher-crashes").value and app.slider(key="sortBucket-crashes").value == 0
    assert not [s for s in app.slider if s.key == "sortBucket-teachers"]  # only counts have buckets
    assert not app.exception


def testSortMetricFails(tierRun):
    """A checked metric whose data couldn't be loaded (the stubbed staff report) is left out and says so; tiers are unchanged."""
    before = tierSizes(tierRun(suggestTiers=False))
    app = tierRun(suggestTiers=False, **{"sortUse-teachers": True})
    assert "couldn't load, not used" in [c.value for c in app.sidebar.caption]
    assert tierSizes(app) == before and not app.exception


def testSortCameras(tierRun):
    """
    Ranking on speed cameras builds the area's borough's cameras even with the layer off, then adds them as a dimension, which
    can only grow the 18-school Tier 1 (fewer schools dominate others); each card counts its cameras within crime.RADIUS, and
    the Tier 1 search keeps the order.
    """
    assert tierSizes(tierRun(suggestTiers=False))[0] == 18
    app = tierRun(**{"sortUse-speedCameras": True})
    assert db.get(f"speedCameras:ST:{speedCameras.version(DATASET)}") is not None and not layer(app, "speedCameras")
    assert tierSizes(app)[0] > 18 and sum(tierSizes(app)) == 20
    assert any(f"speed cameras within {crime.RADIUS} m" in c.value for c in app.caption)
    assert ("speedCameras", True, 0) in app.session_state["tierSearch"]["signature"][-2]
    assert "couldn't load, not used" not in [c.value for c in app.sidebar.caption] and not app.exception


def testCitySortValues(run, monkeypatch, tmp_path_factory):
    """
    Ranked citywide on felonies too, every school in the city (test_ranking's sample, at a directory point in Crown Heights,
    amid the real crime sample) is measured once from its directory point, and the ranking runs on them.
    """
    data = {r["dbn"]: r["data"] for r in test_ranking.sampleSnapshots(tmp_path_factory)["reports"]}
    monkeypatch.setattr(schoolSearch, "schools", lambda: [{"locationCode": dbn[2:], "name": dbn, "type": "DOE",
                                                           "grades": "01,02,03,04,05", "x": -8230000, "y": 4965000}
                                                          for dbn in data])  # directory points in Brooklyn
    monkeypatch.setattr(snapshot, "latestYear", lambda: test_ranking.SAMPLE_YEAR)
    monkeypatch.setattr(snapshot, "fetch", lambda _year, dbn, _reportType, **_kwargs: data[dbn])
    locations = crime.toPoints(test_crime.sampleRows(tmp_path_factory))
    monkeypatch.setattr(crime, "points", lambda _today: locations)
    streamlit.cache_data.clear()  # an earlier test's (empty) directory is cached for the whole process
    streamlit.cache_resource.clear()
    measured = []
    realNearby = crime.nearby
    monkeypatch.setattr(crime, "nearby", lambda *args, **kwargs: measured.append(args[2:4]) or realNearby(*args, **kwargs))
    app, _asked = run(tierCitywide=True, **{"sortUse-felonies": True})
    point = schoolSearch.mercatorToLatLon(-8230000, 4965000)
    assert measured.count(point) == len(data) + 1  # one more: loadCrime's bar scale, over the directory's one place
    assert realNearby(locations, crime.index(locations), *point)[0] > 0
    assert "(tiers ranked citywide)" in captions(app) and not app.exception


def testNoRefreshButton(run):
    """No control re-downloads the data: the sidebar's Refresh data button is gone."""
    app, _asked = run()
    assert "Refresh data" not in [b.label for b in app.button]


def testRefreshThreadOnce(run, monkeypatch):
    """The refresh thread starts once per process, even after Streamlit's caches are cleared and startRefresh runs again."""
    calls, release = [], threading.Event()

    def loop(after):
        """A refresh loop that records its start and blocks until the test ends."""
        calls.append(after)
        release.wait(60)
    monkeypatch.setattr(refresh, "loop", loop)
    streamlit.cache_resource.clear()  # startRefresh already ran in an earlier test, with the fixture's stub
    try:
        run()
        thread = next(t for t in threading.enumerate() if t.name == refresh.THREAD)
        streamlit.cache_data.clear()  # as the refresh thread does after every run
        streamlit.cache_resource.clear()
        run()
    finally:
        release.set()
    thread.join(5)
    assert len(calls) == 1 and not thread.is_alive()
