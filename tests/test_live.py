"""End-to-end smoke test against the real NYC services (opt-in: .venv/bin/pytest -m live)."""
import pytest
import streamlit.testing.v1

import geocode
import police
import snapshot

pytestmark = pytest.mark.live
APP = f"{__file__.rsplit('/tests/', 1)[0]}/app.py"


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


def testAppSearch():
    """A real address yields its district, ranked tabs, tier expanders and yellow-bus lines without exceptions."""
    app = streamlit.testing.v1.AppTest.from_file(APP, default_timeout=900)
    app.run()  # the searchbox component can't be typed into here, so set its result as if a suggestion were picked
    app.session_state["addressSearch"]["result"] = geocode.geocode("280 Albany Ave, Brooklyn")
    app.session_state["showSchoolBus"] = True  # yellow-bus data is downloaded only when its toggle is on
    app.run()
    assert not app.exception
    assert any("District 17" in c.value for c in app.caption)  # the search summary; the map's tier legend may come first
    assert app.tabs and app.expander[0].label.startswith("Tier 1: ")
    assert any("🚌" in c.value for c in app.caption)  # the school cards' yellow-bus lines
