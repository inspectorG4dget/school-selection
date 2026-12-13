"""Unit tests for db, on a throwaway cache; the HTTP server is stubbed."""
import contextlib
import datetime
import json
import sqlite3
import threading
import types

import pytest
import requests

import db


@pytest.fixture
def server(monkeypatch, tmp_path):
    """
    A throwaway cache and a stubbed server answering every request with its current reply.
    :param monkeypatch: pytest fixture. undoes the stubs after the test
    :param tmp_path: pathlib.Path. folder of the throwaway cache
    :return: types.SimpleNamespace. reply (set it to change the server's answer) and calls (keyword arguments of each request)
    """
    monkeypatch.setattr(db, "DBPATH", str(tmp_path / "cache.db"))
    answer = types.SimpleNamespace(reply={"ok": 1}, calls=[])

    def fakeGet(_url, **kwargs):
        """Record the request and answer with the current reply."""
        answer.calls.append(kwargs)
        return types.SimpleNamespace(status_code = 200,
                                     content = json.dumps(answer.reply).encode(),
                                     json = lambda: answer.reply,
                                     raise_for_status = lambda: None,
                                     )
    monkeypatch.setattr(requests, "get", fakeGet)
    return answer


def rows(key):
    """Every stored copy of key as (fetchedAt, checkedAt, hash), oldest first."""
    return db.execute("SELECT fetchedAt, checkedAt, hash FROM cache WHERE key = ? ORDER BY fetchedAt", (key,))


def testCachedGetPassesHeadersAndTimeout(server):
    """Headers and timeout reach the request (the defaults when not given); the answer is cached under its key."""
    assert db.cachedGet("a", "https://example.invalid/a") == {"ok": 1}
    assert db.cachedGet("b", "https://example.invalid/b", headers={"X-Key": "k"}, timeout=5) == {"ok": 1}
    assert db.cachedGet("b", "https://example.invalid/b") == {"ok": 1}  # cached: no third request
    assert [(c["headers"], c["timeout"]) for c in server.calls] == [(db.HEADERS, db.TIMEOUT), ({"X-Key": "k"}, 5)]


def testPutSameValue(server):
    """Storing an identical value moves the newest copy's checkedAt only: no new row."""
    db.put("k", [1, 2])
    (fetchedAt, checkedAt, digest), = rows("k")
    db.put("k", [1, 2])
    (newFetchedAt, newCheckedAt, newDigest), = rows("k")
    assert (newFetchedAt, newDigest) == (fetchedAt, digest) and newCheckedAt > checkedAt and db.get("k") == [1, 2]


def testPutChangedValue(server):
    """A changed value adds a copy and get returns it; the older copy is kept, and a missing key is None."""
    db.put("k", [1])
    db.put("k", [2])
    assert len(rows("k")) == 2 and db.get("k") == [2] and db.get("missing") is None
    db.put("k", [1])  # back to the first value: a third copy, not the first one revived
    assert len(rows("k")) == 3 and db.get("k") == [1]


def testDailyGet(server):
    """Fetched once per date and again on a new date; an unchanged reply adds no copy, a changed one does."""
    today = datetime.date.today()  # copies are dated by the clock
    assert db.dailyGet("daily", today, "https://example.invalid") == {"ok": 1} == db.dailyGet("daily", today, "https://x")
    assert len(server.calls) == 1
    tomorrow = today + datetime.timedelta(days=1)
    assert db.dailyGet("daily", tomorrow, "https://example.invalid") == {"ok": 1}
    assert len(server.calls) == 2 and len(rows("daily")) == 1
    server.reply = {"ok": 2}
    assert db.dailyGet("daily", tomorrow, "https://example.invalid") == {"ok": 2}  # checkedAt is still today's: re-fetched
    assert len(server.calls) == 3 and len(rows("daily")) == 2 and db.execute("SELECT DISTINCT key FROM cache") == [("daily",)]


def testForcing(server):
    """Inside forcing, cachedGet re-fetches cached keys of the listed prefixes only, and only on the calling thread."""
    for key in ("police:precincts", "transit:gtfs_bus", "geocode:x"):
        db.cachedGet(key, "https://example.invalid")
    server.reply = {"ok": 2}
    seen = {}  # key -> value a cachedGet on another thread returned, inside the forcing block

    def otherThread():
        """Read a forced key from a thread that isn't forced."""
        seen["police:precincts"] = db.cachedGet("police:precincts", "https://example.invalid")
    with db.forcing(("police", "transit")):
        assert db.forced("police:precincts") and not db.forced("geocode:x") and not db.forced("policeX:y")
        other = threading.Thread(target=otherThread)
        other.start()
        other.join()
        assert [db.cachedGet(k, "https://example.invalid") for k in ("police:precincts", "transit:gtfs_bus", "geocode:x")] == [
            {"ok": 2}, {"ok": 2}, {"ok": 1}]
    assert seen == {"police:precincts": {"ok": 1}} and len(server.calls) == 5 and not db.forced("police:precincts")
    assert db.cachedGet("transit:gtfs_bus", "https://example.invalid") == {"ok": 2} and len(server.calls) == 5  # forcing over


def testMigration(monkeypatch, tmp_path):
    """An old-schema cache is converted in place: every row kept with its key and value, no old table left behind."""
    monkeypatch.setattr(db, "DBPATH", str(tmp_path / "old.db"))
    old = {"crashes:2026-12-08": [1], "crashes:2026-12-09": [1, 2], "latestYear": 2025, "page": "<html>"}
    with contextlib.closing(sqlite3.connect(db.DBPATH)) as conn, conn:
        conn.execute("CREATE TABLE cache (key TEXT PRIMARY KEY, value TEXT)")
        conn.executemany("INSERT INTO cache VALUES (?, ?)", [(k, json.dumps(v)) for k, v in old.items()])
    assert {k: db.get(k) for k in old} == old
    assert db.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name") == [("cache",), ("eligibility",)]
    assert all(fetchedAt == checkedAt and digest == db.pack(json.dumps(old[k]))[0]
               for k in old for fetchedAt, checkedAt, digest in rows(k))
    db.put("latestYear", 2025)  # unchanged after the migration: no new copy
    assert len(rows("latestYear")) == 1
