"""Unit tests for refresh, on a throwaway cache with every data module's fetch stubbed."""
import datetime

import pytest

import classSize
import constituents
import crashes
import crime
import db
import eligibility
import geocode
import police
import refresh
import schoolBus
import schoolSearch
import snapshot
import speedCameras
import transit

TODAY = datetime.date.today()
YEAR = 2025  # what both stubbed latestYear functions return
MODULES = {m.__name__: m for m in (classSize, constituents, crashes, crime, eligibility, geocode, police, schoolBus,
                                   schoolSearch, snapshot, speedCameras, transit)}  # name -> data module refresh fetches from
EVERY_RUN = [("crashes.recent", (TODAY,)), ("crime.points", (TODAY,)), ("crime.reportDates", (TODAY,)),
             ("classSize.latest", (TODAY,)), ("constituents.latest", (TODAY,)), ("speedCameras.dataset", (TODAY,)),
             ("eligibility.refresh", ())]
WEEKLY = ([("schoolSearch.polygons", (layer,)) for layer in schoolSearch.LAYERS]
          + [("schoolSearch.schools", ()), ("transit.network", ("subway",)), ("transit.network", ("bus",)),
             ("police.precincts", ()), ("police.boundaries", ()), ("schoolBus.latestYear", ()),
             ("schoolBus.stopToSchool", (YEAR,)), ("schoolBus.routes", (YEAR,)), ("schoolBus.delays", (YEAR,)),
             ("snapshot.latestYear", ()), ("snapshot.schoolIndex", (YEAR,)), ("snapshot.metricDefinitions", (YEAR,))])
SCHOOL = {"primaryAddressLine": "800 Gates Ave", "boroughName": "Brooklyn", "zip": "11221"}  # the stubbed directory's school
ROW = {"dbn": "16K026", "report_type": "EMS"}  # the stubbed Snapshot index's row
REPLIES = {"snapshot.schoolIndex": [ROW], "schoolSearch.schools": [SCHOOL]}  # stub -> reply; the others return YEAR
PREFETCH = [("snapshot.latestYear", ()), ("snapshot.schoolIndex", (YEAR,)), ("schoolSearch.schools", ())]  # in this order
PREFETCHED = [("snapshot.fetch", (YEAR, "16K026", "EMS", True)),
              ("geocode.geocode", (geocode.schoolAddress(SCHOOL),))]  # in any order: downloaded in parallel


@pytest.fixture
def calls(monkeypatch, tmp_path):
    """
    A throwaway cache and every fetch refresh makes stubbed, recording its calls.
    :param monkeypatch: pytest fixture. undoes the stubs after the test
    :param tmp_path: pathlib.Path. folder of the throwaway cache
    :return: list of (str, tuple, bool). each call's "module.function" name, arguments, and whether the WEEKLY prefixes were
             being forced
    """
    monkeypatch.setattr(db, "DBPATH", str(tmp_path / "cache.db"))
    answer = []

    def stub(name):
        """A fetch that records its call and returns its REPLIES entry, else YEAR (the year, for the latestYear functions)."""
        def fetch(*args):
            """Record the call."""
            answer.append((name, args, all(db.forced(f"{prefix}:x") for prefix in refresh.WEEKLY)))
            return REPLIES.get(name, YEAR)
        return fetch
    for name, _args in EVERY_RUN + WEEKLY + PREFETCHED:
        module, function = name.split(".")
        monkeypatch.setattr(MODULES[module], function, stub(name))
    return answer


def testDaily(calls):
    """A daily run calls the every-run fetches only, unforced, and records its time."""
    refresh.run()
    assert calls == [(name, args, False) for name, args in EVERY_RUN]
    assert datetime.datetime.fromisoformat(db.get("refresh:lastRun")).date() == TODAY


def testWeekly(calls):
    """A weekly run also re-fetches the data under fixed keys, with their prefixes forced, then every school's Snapshot and
    geocode, unforced (served from the cache when already there)."""
    refresh.run(weekly=True)
    ordered = ([(name, args, False) for name, args in EVERY_RUN] + [(name, args, True) for name, args in WEEKLY]
               + [(name, args, False) for name, args in PREFETCH])
    assert calls[:len(ordered)] == ordered
    assert sorted(calls[len(ordered):]) == sorted((name, args, False) for name, args in PREFETCHED)
    assert not db.forced("police:precincts")  # forcing ends with the run


def testFailures(calls, monkeypatch, caplog):
    """A failing fetch is logged and the rest still run; a year that can't be found skips that year's fetches."""
    def fail(*_args):
        """A fetch whose server is down."""
        raise ConnectionError("down")
    monkeypatch.setattr(crime, "points", fail)
    monkeypatch.setattr(schoolBus, "latestYear", fail)
    monkeypatch.setattr(geocode, "geocode", fail)
    refresh.run(weekly=True)
    names = [name for name, _args, _forced in calls]
    assert "crime.points" not in names and not [n for n in names if n.startswith("schoolBus.")]
    assert "crime.reportDates" in names and "snapshot.fetch" in names and db.get("refresh:lastRun") is not None
    assert len([r for r in caplog.records if r.message.startswith("Refresh failed: ")]) == 3


def testSecondsUntil():
    """The next run is later today before HOUR, else tomorrow."""
    assert refresh.secondsUntil(4, datetime.datetime(2026, 12, 9, 3, 30)) == 30 * 60
    assert refresh.secondsUntil(4, datetime.datetime(2026, 12, 9, 4, 0)) == 24 * 3600
    assert refresh.secondsUntil(4, datetime.datetime(2026, 12, 9, 23, 0)) == 5 * 3600
