"""Unit tests for db, on a throwaway cache; the HTTP server is stubbed."""
import types

import requests

import db


def testForgetOthers(monkeypatch, tmp_path):
    """Every other version of a key's data is dropped; keys that merely start alike, and other prefixes, are kept."""
    monkeypatch.setattr(db, "DBPATH", str(tmp_path / "cache.db"))
    for key in ("crashes:2026-12-08", "crashes:2026-12-09", "crashesMax:2026-12-08", "crime:2026-12-08"):
        db.put(key, [])
    db.forgetOthers("crashes", "crashes:2026-12-09")
    assert sorted(k for (k,) in db.execute("SELECT key FROM cache")) == ["crashes:2026-12-09", "crashesMax:2026-12-08",
                                                                         "crime:2026-12-08"]
    db.forgetOthers("crashes", "")  # "" matches no key: every version goes
    assert db.get("crashes:2026-12-09") is None and db.get("crime:2026-12-08") == []


def testCachedGetPassesHeadersAndTimeout(monkeypatch, tmp_path):
    """Headers and timeout reach the request (the defaults when not given); the answer is cached under its key."""
    monkeypatch.setattr(db, "DBPATH", str(tmp_path / "cache.db"))
    calls = []  # keyword arguments of each request
    reply = types.SimpleNamespace(status_code=200, json=lambda: {"ok": 1}, raise_for_status=lambda: None)
    monkeypatch.setattr(requests, "get", lambda _url, **kwargs: (calls.append(kwargs), reply)[1])
    assert db.cachedGet("a", "https://example.invalid/a") == {"ok": 1}
    assert db.cachedGet("b", "https://example.invalid/b", headers={"X-Key": "k"}, timeout=5) == {"ok": 1}
    assert db.cachedGet("b", "https://example.invalid/b") == {"ok": 1}  # cached: no third request
    assert [(c["headers"], c["timeout"]) for c in calls] == [(db.HEADERS, db.TIMEOUT), ({"X-Key": "k"}, 5)]
