"""
Scheduled re-fetch of the app's data into the cache database: daily datasets every run, and on weekly runs also the data
cached under fixed keys (polygons, directory, transit, police, school bus, Snapshot index), which is otherwise never
re-fetched, and whatever a search would fetch per school that isn't cached yet (Snapshots, address geocodes). The app runs
it on a background thread (loop); `python refresh.py [--weekly]` runs it once by hand.
"""
import argparse
import concurrent.futures
import datetime
import logging
import threading
import time

import classSize
import constituents
import crashes
import crime
import db
import eligibility
import geocode
import police
import schoolBus
import schoolSearch
import snapshot
import speedCameras
import transit

WEEKLY = ("police", "transit", "polygons", "schools", "opt", "snapshotIndex", "snapshotShell", "snapshotBundle", "layout",
          "latestYear")  # key prefixes re-fetched on weekly runs; lookups and source-versioned keys never are
HOUR = 4  # local time (New York on the server) of the daily run
SUNDAY = 6  # datetime.date.weekday() of the weekly run
WORKERS = 4  # parallel per-school downloads, as the app's own (app.WORKERS): polite to the city's servers
THREAD = "dataRefresh"  # name of the background thread, by which startOnce finds it
lock = threading.Lock()  # held while startOnce checks for and starts the thread


def attempt(function, *args):
    """Return function(*args); on any failure log it and return None, so a failed fetch doesn't stop the others."""
    try:
        return function(*args)
    except Exception as e:  # the previous copy stays in the database and is served
        name = f"{function.__module__}.{function.__name__}"
        logging.warning(f"Refresh failed: {name = } {e = }")
        return None


def run(weekly=False):
    """
    Re-fetch the data into the cache database, each fetch on its own (one failing doesn't stop the rest), then record the
    run's time under refresh:lastRun. Streamlit's in-memory caches are left alone.
    :param weekly: bool. True to also re-fetch the data cached under fixed keys (the WEEKLY prefixes) and fetch every school's
                   uncached Snapshot and geocode
    """
    today = datetime.date.today()
    for function in (crashes.recent, crime.points, crime.reportDates, classSize.latest, constituents.latest,
                     speedCameras.dataset):
        attempt(function, today)
    attempt(eligibility.refresh)
    if weekly:
        refetchFixed()
        prefetchSchools()
    db.put("refresh:lastRun", datetime.datetime.now().isoformat())


def refetchFixed():
    """Re-fetch the data cached under fixed keys (the WEEKLY prefixes), each fetch on its own."""
    with db.forcing(WEEKLY):
        for layer in schoolSearch.LAYERS:
            attempt(schoolSearch.polygons, layer)
        attempt(schoolSearch.schools)
        for mode in ("subway", "bus"):
            attempt(transit.network, mode)
        attempt(police.precincts)
        attempt(police.boundaries)
        for module, functions in ((schoolBus, (schoolBus.stopToSchool, schoolBus.routes, schoolBus.delays)),
                                  (snapshot, (snapshot.schoolIndex, snapshot.metricDefinitions))):
            year = attempt(module.latestYear)  # the newest year's data, skipped when the year can't be found
            for function in functions if year is not None else ():
                attempt(function, year)


def prefetchSchools():
    """
    Download what a search fetches per school, for every school in the city, so that no district's first search waits: the
    newest year's Snapshot reports (every row of its index) and the geocode of every directory school's address. Both are
    cached for good, so after the first run only new schools, changed addresses and a new Snapshot year are fetched.
    """
    year = attempt(snapshot.latestYear)
    index = attempt(snapshot.schoolIndex, year) if year is not None else None
    schools = attempt(schoolSearch.schools)
    with concurrent.futures.ThreadPoolExecutor(WORKERS) as pool:  # leaving the block waits for every download
        for row in index if index is not None else []:
            pool.submit(attempt, snapshot.fetch, year, row["dbn"], row["report_type"], True)  # skipErrors, as the app's search
        for school in schools if schools is not None else []:
            pool.submit(attempt, geocode.geocode, geocode.schoolAddress(school))


def secondsUntil(hour, now):
    """Seconds from now (a local datetime) to the next hour:00 local time, today's or tomorrow's; DST-aware via timestamps."""
    target = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    target = target if target > now else target + datetime.timedelta(days=1)
    return target.timestamp() - now.timestamp()


def loop(after):
    """
    Refresh forever: at once when the database was never refreshed (weekly) or not in the last day, then every day at HOUR,
    weekly on Sundays.
    :param after: function. called after every run, e.g. to clear and re-warm the app's in-memory caches
    """
    lastRun = db.get("refresh:lastRun")
    if lastRun is None or datetime.datetime.now() - datetime.datetime.fromisoformat(lastRun) > datetime.timedelta(days=1):
        run(weekly = lastRun is None or datetime.date.today().weekday() == SUNDAY)
        after()
    while True:
        time.sleep(secondsUntil(HOUR, datetime.datetime.now()))
        run(weekly = datetime.date.today().weekday() == SUNDAY)
        after()


def startOnce(target):
    """
    Start target on a daemon thread named THREAD unless one is running. The guard lives here, not in app.py, because
    Streamlit re-executes app.py (and clears its cache_resource functions) while this module stays imported.
    :param target: function. the thread's body, e.g. a call to loop
    :return: None. the thread runs in the background
    """
    with lock:
        if any(t.name == THREAD for t in threading.enumerate()):
            return
        threading.Thread(target=target, name=THREAD, daemon=True).start()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser(description="Re-fetch the app's data into the cache database once.")
    parser.add_argument("--weekly", action="store_true", help="also re-fetch the data cached under fixed keys")
    run(weekly=parser.parse_args().weekly)
