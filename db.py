"""
SQLite-backed fetch cache: every remote response is stored in DATA_DIR/schools.db and re-read from there. Every version of
every dataset is kept (no row is ever deleted), so the data's history can be analysed later.
"""
import contextlib
import datetime
import hashlib
import json
import os
import sqlite3
import threading
import time
import zlib

import requests

DATA_DIR = os.environ.get("DATA_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "DataFiles"))  # Render: a disk
DBPATH = os.path.join(DATA_DIR, "schools.db")
TIMEOUT = 60  # seconds per HTTP request
HEADERS = {"User-Agent": "school-selection/0.1"}  # generic client name, no personal details
RETRIES = 4  # attempts per request while the server answers 5xx (NYC Open Data often returns a passing 503)
CACHE_TABLE = ("CREATE TABLE IF NOT EXISTS cache"  # one row per copy of a key's data; the newest fetchedAt is the one served
               " (key TEXT, fetchedAt TEXT, checkedAt TEXT, hash TEXT, value BLOB, PRIMARY KEY (key, fetchedAt))")
checked = set()  # database paths whose cache table this process has already checked for the old schema
forcedPrefixes = threading.local()  # .prefixes: key prefixes this thread re-fetches whatever is cached (set by forcing)


def pack(text):
    """SHA-256 hex digest and zlib-compressed UTF-8 bytes of a JSON text: its cache table hash and value."""
    return hashlib.sha256(text.encode()).hexdigest(), zlib.compress(text.encode())


def migrate(conn):
    """
    Convert an old-schema cache table (key PRIMARY KEY, JSON text value) to CACHE_TABLE in one transaction, keeping every row
    with its key as-is (old "prefix:YYYY-MM-DD" keys become history rows), fetched and checked now.
    :param conn: sqlite3.Connection. an open connection to the database
    :return: None. the table is converted in place
    """
    conn.execute("BEGIN IMMEDIATE")  # under the write lock: a thread or process migrating at once waits, then finds it done
    columns = {c[1] for c in conn.execute("PRAGMA table_info(cache)")}
    if not columns or "fetchedAt" in columns:
        conn.commit()  # no cache table yet (connect creates it), or already the new schema
        return
    now = datetime.datetime.now().isoformat()
    conn.execute("ALTER TABLE cache RENAME TO cacheOld")
    conn.execute(CACHE_TABLE)
    conn.executemany("INSERT INTO cache VALUES (?, ?, ?, ?, ?)",
                     ((key, now, now, *pack(value)) for key, value in conn.execute("SELECT key, value FROM cacheOld").fetchall()))
    conn.execute("DROP TABLE cacheOld")
    conn.commit()


def connect():
    """Open the cache database, creating the folder and the cache and eligibility tables on first use (migrating an old cache)."""
    os.makedirs(os.path.dirname(DBPATH), exist_ok=True)
    answer = sqlite3.connect(DBPATH, timeout=30)
    if DBPATH not in checked:  # once per database per process
        migrate(answer)
        checked.add(DBPATH)
    answer.execute(CACHE_TABLE)
    answer.execute("CREATE TABLE IF NOT EXISTS eligibility"  # every version of the bus-eligibility table, keyed by hash
                   " (hash TEXT PRIMARY KEY, rawText TEXT, parsed TEXT, storedAt TEXT)")
    return answer


def execute(sql, params=()):
    """Run one statement in a fresh connection, commit, and close it (a bare `with conn` would leak the file handle)."""
    with contextlib.closing(connect()) as conn, conn:
        return conn.execute(sql, params).fetchall()


def newest(key):
    """The newest stored copy of key as (fetchedAt, checkedAt, hash, compressed value), or None if key was never stored."""
    rows = execute("SELECT fetchedAt, checkedAt, hash, value FROM cache WHERE key = ? ORDER BY fetchedAt DESC LIMIT 1", (key,))
    return rows[0] if rows else None


def get(key):
    """Return the newest cached JSON value stored under key, or None if absent."""
    row = newest(key)
    return json.loads(zlib.decompress(row[3])) if row is not None else None


def put(key, value):
    """
    Store a JSON-serialisable value under key: a new copy when it differs from the newest one, else only that copy's checkedAt
    moves to now. No copy is ever deleted or overwritten.
    """
    digest, packed = pack(json.dumps(value))
    now = datetime.datetime.now().isoformat()
    row = newest(key)
    if row is not None and row[2] == digest:
        execute("UPDATE cache SET checkedAt = ? WHERE key = ? AND fetchedAt = ?", (now, key, row[0]))
    else:
        execute("INSERT INTO cache VALUES (?, ?, ?, ?, ?)", (key, now, now, digest, packed))


@contextlib.contextmanager
def forcing(prefixes):
    """Within the block, cachedGet on this thread (not visitors') re-fetches keys whose prefix, before any ":", is in prefixes."""
    previous = getattr(forcedPrefixes, "prefixes", ())
    forcedPrefixes.prefixes = prefixes
    try:
        yield
    finally:
        forcedPrefixes.prefixes = previous


def forced(key):
    """True when this thread is inside forcing() for key's prefix."""
    return key.split(":")[0] in getattr(forcedPrefixes, "prefixes", ())


def cachedGet(key, url, params=None, text=False, parse=None, headers=HEADERS, timeout=TIMEOUT, force=False):
    """
    Return the response for url from the cache, fetching and caching it on a miss.
    :param key: str. cache key, unique per logical request
    :param url: str. URL to GET
    :param params: dict or None. query-string parameters
    :param text: bool. True to cache the body as text, False to parse it as JSON
    :param parse: function or None. turns the raw body (bytes) into the JSON-serialisable value to cache, overriding text
    :param headers: dict. HTTP headers, e.g. HEADERS plus an API key
    :param timeout: float. seconds to wait for the server, for queries slower than TIMEOUT
    :param force: bool. True to fetch even when a copy is cached (as does forcing() for key's prefix)
    :return: str, dict or list, or None when the server answers 404
    """
    answer = None if force or forced(key) else get(key)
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


def dailyGet(prefix, version, url, params=None, parse=None, timeout=TIMEOUT):
    """
    cachedGet for data the source keeps updating: cached under the key prefix, re-fetched unless the newest copy was fetched
    or confirmed unchanged on the version's date. A changed reply adds a copy; the older ones are kept.
    :param prefix: str. cache key, unique per dataset
    :param version: datetime.date. the day the data is for: today
    :param url: str. URL to GET
    :param params: dict or None. query-string parameters
    :param parse: function or None. turns the raw body (bytes) into the JSON-serialisable value to cache
    :param timeout: float. seconds to wait for the server
    :return: str, dict or list, as cachedGet
    """
    row = newest(prefix)
    current = row is not None and row[1][:10] == version.isoformat()  # checkedAt's date
    return cachedGet(prefix, url, params=params, parse=parse, timeout=timeout, force=not current)
