"""SQLite-backed fetch cache: every remote response is stored once in DataFiles/schools.db and re-read from there."""
import contextlib
import json
import os
import sqlite3
import time

import requests

DBPATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "DataFiles", "schools.db")
TIMEOUT = 60  # seconds per HTTP request
HEADERS = {"User-Agent": "school-selection/0.1"}  # generic client name, no personal details
RETRIES = 4  # attempts per request while the server answers 5xx (NYC Open Data often returns a passing 503)


def connect():
    """Open the cache database, creating the folder and the cache and eligibility tables on first use."""
    os.makedirs(os.path.dirname(DBPATH), exist_ok=True)
    answer = sqlite3.connect(DBPATH, timeout=30)
    answer.execute("CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, value TEXT)")
    answer.execute("CREATE TABLE IF NOT EXISTS eligibility"  # every version of the bus-eligibility table; kept by clear()
                   " (hash TEXT PRIMARY KEY, rawText TEXT, parsed TEXT, storedAt TEXT)")
    return answer


def execute(sql, params=()):
    """Run one statement in a fresh connection, commit, and close it (a bare `with conn` would leak the file handle)."""
    with contextlib.closing(connect()) as conn, conn:
        return conn.execute(sql, params).fetchall()


def get(key):
    """Return the cached JSON value stored under key, or None if absent."""
    rows = execute("SELECT value FROM cache WHERE key = ?", (key,))
    return json.loads(rows[0][0]) if rows else None


def put(key, value):
    """Store a JSON-serialisable value under key, replacing any previous one."""
    execute("INSERT OR REPLACE INTO cache (key, value) VALUES (?, ?)", (key, json.dumps(value)))


def clear():
    """Delete every cached row (used by the 'Refresh data' button)."""
    execute("DELETE FROM cache")


def cachedGet(key, url, params=None, text=False, parse=None, headers=HEADERS, timeout=TIMEOUT):
    """
    Return the response for url from the cache, fetching and caching it on a miss.
    :param key: str. cache key, unique per logical request
    :param url: str. URL to GET
    :param params: dict or None. query-string parameters
    :param text: bool. True to cache the body as text, False to parse it as JSON
    :param parse: function or None. turns the raw body (bytes) into the JSON-serialisable value to cache, overriding text
    :param headers: dict. HTTP headers, e.g. HEADERS plus an API key
    :param timeout: float. seconds to wait for the server, for queries slower than TIMEOUT
    :return: str, dict or list, or None when the server answers 404
    """
    answer = get(key)
    if answer is not None:
        return answer
    for attempt in range(RETRIES):
        response = requests.get(url, params=params, headers=headers, timeout=timeout)
        if response.status_code < 500:
            break
        time.sleep(2 ** attempt if attempt < RETRIES - 1 else 0)  # 1, 2, 4 s between attempts; no wait after the last
    if response.status_code == 404:
        return None  # not cached, so a later publication is picked up
    response.raise_for_status()
    answer = parse(response.content) if parse is not None else response.text if text else response.json()
    put(key, answer)
    return answer


def forgetOthers(prefix, key):
    """Delete every cached row whose key starts with "prefix:" except key itself: the older versions of key's data."""
    execute("DELETE FROM cache WHERE key LIKE ? AND key != ?", (f"{prefix}:%", key))


def dailyGet(prefix, version, url, params=None, parse=None, timeout=TIMEOUT):
    """
    cachedGet for data the source keeps updating: cached under a key for its version, deleting the copies of other versions.
    :param prefix: str. cache key prefix, unique per dataset (the key is "prefix:version")
    :param version: datetime.date or str. the copy's version: today's date for data re-read daily, or a dataset's update stamp
    :param url: str. URL to GET
    :param params: dict or None. query-string parameters
    :param parse: function or None. turns the raw body (bytes) into the JSON-serialisable value to cache
    :param timeout: float. seconds to wait for the server
    :return: str, dict or list, as cachedGet
    """
    key = f"{prefix}:{version}"
    forgetOthers(prefix, key)
    return cachedGet(key, url, params=params, parse=parse, timeout=timeout)
