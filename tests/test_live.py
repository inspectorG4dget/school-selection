"""End-to-end smoke test against the real NYC services (opt-in: .venv/bin/pytest -m live)."""
import datetime
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.request

import pytest
import streamlit.testing.v1

import geocode
import police
import refresh
import snapshot
import speedCameras

pytestmark = pytest.mark.live
APP = f"{__file__.rsplit('/tests/', 1)[0]}/app.py"
WRAPPER = """import runpy
import sys

import streamlit as st

sys.path.insert(0, {root!r})
import refresh
refresh.loop = lambda _after: None  # no background refresh competing with the test's downloads
st.session_state.setdefault("myLocation", {location!r})  # as if located: the searchbox can't be typed into by the agent API
runpy.run_path({app!r}, run_name="__main__")
"""  # a server's script: the app, with an address already searched


def testServicesRespond():
    """GeoSearch, the Snapshot index and the layout metadata are reachable and parse."""
    assert geocode.geocode("280 Albany Ave, Brooklyn")["label"].startswith("280 ALBANY")
    assert geocode.suggest("280 alb")[0][0].startswith("280 ALBANY")
    year = snapshot.latestYear()
    assert snapshot.schoolIndex(year)
    assert {"ES", "MS", "HS"} <= set(snapshot.metricDefinitions(year))


def testPrecinctsLocated():
    """Every precinct on the NYPD's page is found by GeoSearch, inside the five boroughs."""
    located = [police.locate(p) for p in police.precincts()]
    assert len(located) >= 77 and all(p is not None and 40.49 < p["lat"] < 40.92 and -74.26 < p["lon"] < -73.69 for p in located)


def testSpeedCamerasLocated():
    """At least 90% of Staten Island's speed camera places are located by Geoclient, inside the borough."""
    if not speedCameras.geoclientKey() and os.environ.get("GITHUB_EVENT_NAME") == "pull_request":
        pytest.skip(f"{speedCameras.KEY_VARIABLE} isn't available to this pull request (Dependabot or a fork)")
    data = speedCameras.dataset(datetime.date.today())
    places = speedCameras.locations([r for p in speedCameras.periods(data, datetime.date.today())
                                     for r in speedCameras.tickets(data, "ST", p)])
    located = [c for c in (speedCameras.locate(p, "ST") for p in places) if c is not None]
    assert len(located) >= 0.9 * len(places), f"{len(located) = } of {len(places) = }"
    assert all(40.49 < c["lat"] < 40.65 and -74.26 < c["lon"] < -74.05 for c in located)


def testAppSearch(monkeypatch):
    """A real address yields its district, ranked tabs, tier expanders and yellow-bus lines without exceptions."""
    monkeypatch.setattr(refresh, "loop", lambda _after: None)  # no background refresh competing with the test's downloads
    app = streamlit.testing.v1.AppTest.from_file(APP, default_timeout=900)
    app.run()  # the searchbox component can't be typed into here, so set its result as if a suggestion were picked
    app.session_state["addressSearch"]["result"] = geocode.geocode("280 Albany Ave, Brooklyn")
    app.session_state["showSchoolBus"] = True  # yellow-bus data is downloaded only when its toggle is on
    app.session_state["showSpeedCameras"] = True  # drawn only with a Geoclient key; Brooklyn's are built the first time
    app.run()
    assert not app.exception
    assert any("District 17" in c.value for c in app.caption)  # the search summary; the map's tier legend may come first
    assert app.tabs and app.expander[0].label.startswith("Tier 1: ")
    assert any("🚌" in c.value for c in app.caption)  # the school cards' yellow-bus lines
    if speedCameras.geoclientKey():
        assert any("busiest camera in Brooklyn" in c.value for c in app.caption)  # the speed camera legend


@pytest.fixture
def agent(tmp_path, request):
    """
    A real Streamlit server running the app on 280 Albany Ave, driven through its agent API (which, like a browser and
    unlike AppTest, reruns only the fragment a click happened in, e.g. an open dialog).
    :param tmp_path: pathlib.Path. folder of the server's script and log
    :param request: pytest fixture. stops the server after the test
    :return: tuple (function(body) -> dict: sends one agent API request, returns the app's snapshot; pathlib.Path: the log)
    """
    outfilepath = tmp_path / "searched.py"
    outfilepath.write_text(WRAPPER.format(root = os.path.dirname(APP),
                                          location = geocode.geocode("280 Albany Ave, Brooklyn"),
                                          app = APP,
                                          ))
    with socket.socket() as free:
        free.bind(("localhost", 0))
        port = free.getsockname()[1]
    log = tmp_path / "server.log"
    with open(log, "w") as outfile:
        server = subprocess.Popen([sys.executable, "-m", "streamlit", "run", str(outfilepath), "--server.port", str(port),
                                   "--server.headless", "true", "--server.enableAgentApi", "true"],
                                  stdout = outfile,
                                  stderr = subprocess.STDOUT,
                                  )
    request.addfinalizer(lambda: server.terminate() or server.wait())
    url = f"http://localhost:{port}/_stcore"
    for _ in range(60):  # until the server answers
        try:
            urllib.request.urlopen(f"{url}/health", timeout=5)
            break
        except OSError:
            time.sleep(1)

    def post(body):
        """Send one agent API request; return the snapshot of the finished run."""
        sent = urllib.request.Request(f"{url}/agent/interact", json.dumps(body).encode(), {"content-type": "application/json"})
        with urllib.request.urlopen(sent, timeout=900) as infile:
            return json.load(infile)
    return post, log


def tier1Size(snapshot):
    """The size of the open tab's Tier 1, from the first tier expander's label (e.g. "Tier 1: 23 schools")."""
    return int(re.search(r'"Tier \d+(?: citywide)?: (\d+) schools"', json.dumps(snapshot["tree"])).group(1))


def trigger(snapshot, label):
    """The key of the button with this label, or None if the page doesn't show one."""
    return next((a["key"] for a in snapshot["actions"] if a["kind"] == "trigger" and a.get("label") == label), None)


def testTierSuggestionButtons(agent):
    """
    In a real session the Tier 1 suggestion pops up; Apply closes it and re-ranks the whole page at once, with its toast
    drawn by the page rather than by the callback (drawing there blanked the page); No thanks closes it, changing nothing.
    """
    post, log = agent
    for button in ("Apply", "No thanks"):
        snap = post({})
        session, size = snap["session_id"], tier1Size(snap)
        snap = post({"session_id": session, "widget_state": {"tierTarget": min(size - 1, 20)}})  # Tier 1 is now too big
        for _ in range(60):  # every request is a full rerun, which checks the search (as a browser does every 2 s)
            if trigger(snap, button) is not None:
                break
            time.sleep(2)
            snap = post({"session_id": session})
        snap = post({"session_id": session, "trigger": {"key": trigger(snap, button)}})
        assert snap["status"] == "ready" and trigger(snap, button) is None  # closed
        assert (tier1Size(snap) < size) == (button == "Apply")  # re-ranked by the click's own rerun
        assert ("Ranking settings updated" in json.dumps(snap["tree"])) == (button == "Apply")
    assert "fragment rerun was triggered with a callback" not in log.read_text()
