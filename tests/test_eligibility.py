"""Unit tests for eligibility, on the real eligibility page saved once to DataFiles/testData/; Claude is never called."""
import json
import os
import types

import anthropic
import pytest
import requests

import db
import eligibility

TEST_DATA = os.path.join(os.path.dirname(db.DBPATH), "testData")
RULES = [{"grades": [0, 1, 2], "minMiles": 0, "service": "none"},  # the table as of 2026-12, transcribed by hand
         {"grades": [0, 1, 2], "minMiles": 0.5, "service": "busOrOmny"},
         {"grades": [0, 1, 2], "minMiles": 1, "service": "busOrOmny"},
         {"grades": [0, 1, 2], "minMiles": 1.5, "service": "busOrOmny"},
         {"grades": [3, 4, 5, 6], "minMiles": 0, "service": "none"},
         {"grades": [3, 4, 5, 6], "minMiles": 0.5, "service": "omny"},
         {"grades": [3, 4, 5, 6], "minMiles": 1, "service": "busOrOmny"},
         {"grades": [3, 4, 5, 6], "minMiles": 1.5, "service": "busOrOmny"},
         {"grades": list(range(7, 13)), "minMiles": 0, "service": "none"},
         {"grades": list(range(7, 13)), "minMiles": 0.5, "service": "omny"},
         {"grades": list(range(7, 13)), "minMiles": 1, "service": "omny"},
         {"grades": list(range(7, 13)), "minMiles": 1.5, "service": "omny"}]


def samplePage():
    """HTML of the eligibility page, downloaded the first time only."""
    infilepath = os.path.join(TEST_DATA, "bus-eligibility.html")
    if not os.path.exists(infilepath):
        response = requests.get(eligibility.URL, headers=db.HEADERS, timeout=db.TIMEOUT)
        response.raise_for_status()
        os.makedirs(TEST_DATA, exist_ok=True)
        with open(infilepath, "w") as outfile:
            outfile.write(response.text)
    with open(infilepath) as infile:
        return infile.read()


class FakeClient:
    """Stands in for anthropic.Anthropic: records the request and answers with the given stop reason and rules."""
    sent = []  # every request's keyword arguments

    def __init__(self, stopReason="end_turn", rules=RULES):
        self.beta = types.SimpleNamespace(messages=types.SimpleNamespace(create=self.create))
        self.stopReason, self.rules = stopReason, rules

    def create(self, **kwargs):
        """Record the request; reply with a thinking block and the rules as JSON text."""
        FakeClient.sent.append(kwargs)
        return types.SimpleNamespace(stop_reason = self.stopReason,
                                     content = [types.SimpleNamespace(type="thinking", thinking=""),
                                                types.SimpleNamespace(type="text", text=json.dumps({"rules": self.rules}))],
                                     )


@pytest.fixture
def tempDb(monkeypatch, tmp_path):
    """Point the database at an empty file for the test."""
    monkeypatch.setattr(db, "DBPATH", str(tmp_path / "test.db"))


@pytest.fixture
def page(monkeypatch):
    """Serve the saved page to requests.get; set .text to change it, or .error to make the fetch fail."""
    served = types.SimpleNamespace(text=samplePage(), error=None)

    def fakeGet(_url, **_kwargs):
        """The served page, or the served error raised."""
        if served.error is not None:
            raise served.error
        return types.SimpleNamespace(text=served.text, raise_for_status=lambda: None)
    monkeypatch.setattr(requests, "get", fakeGet)
    return served


def testTableText():
    """The table comes out as a header and three grade rows, cells in order, markup and extra spaces removed."""
    lines = eligibility.tableText(samplePage()).split("\n")
    assert len(lines) == 4 and lines[0].startswith("Grade Level | Distance Code A: Less than 0.5 mile")
    assert lines[2] == "Grades 3-6 | Not Eligible | OMNY card only | School Bus or OMNY card | School Bus or OMNY card"
    assert eligibility.tableText("<p>no table</p>") == ""


def testService():
    """Each grade and distance gets its cell's service; a boundary distance falls in the column above it."""
    assert eligibility.service(RULES, 0, 0.3) == "none"
    assert eligibility.service(RULES, 0, 0.5) == "busOrOmny"
    assert eligibility.service(RULES, 4, 0.7) == "omny" and eligibility.service(RULES, 4, 1.2) == "busOrOmny"
    assert eligibility.service(RULES, 9, 3) == "omny"
    assert eligibility.service(RULES, 13, 3) is None


def testParseTable(monkeypatch):
    """The request uses the model, fallbacks and schema, and carries the table; a refusal gives None."""
    monkeypatch.setattr(anthropic, "Anthropic", FakeClient)
    FakeClient.sent.clear()
    assert eligibility.parseTable("TABLE TEXT") == RULES
    sent = FakeClient.sent[0]
    assert sent["model"] == "claude-opus-5-5" and sent["fallbacks"] == "default"
    assert sent["output_config"]["format"]["schema"] == eligibility.SCHEMA
    assert sent["messages"][0]["content"].endswith("TABLE TEXT")
    monkeypatch.setattr(anthropic, "Anthropic", lambda: FakeClient(stopReason="refusal"))
    assert eligibility.parseTable("TABLE TEXT") is None


def testRefresh(monkeypatch, tempDb, page):
    """Claude parses a table only when its text is new; failures fall back to the last parsed rules, or None."""
    parsed = []  # tables sent to the fake parser
    monkeypatch.setattr(eligibility, "parseTable", lambda text: parsed.append(text) or RULES)
    assert eligibility.refresh() == RULES and len(parsed) == 1
    assert eligibility.refresh() == RULES and len(parsed) == 1  # unchanged: no new parse
    page.text = page.text.replace("OMNY card only", "OMNY card", 1)  # the city edits the table
    newRules = RULES[:1]
    monkeypatch.setattr(eligibility, "parseTable", lambda text: parsed.append(text) or newRules)
    assert eligibility.refresh() == newRules and len(parsed) == 2
    page.text += "<table><tr><td>another edit</td></tr></table>"  # not the first table: no change
    assert eligibility.refresh() == newRules and len(parsed) == 2

    def noCredentials(_text):
        """What the SDK raises when no credentials are configured."""
        raise TypeError("Could not resolve authentication method")
    page.text = page.text.replace("Not Eligible", "Ineligible", 1)
    monkeypatch.setattr(eligibility, "parseTable", noCredentials)
    assert eligibility.refresh() == newRules  # unparsed edit: the last parsed rules
    page.error = requests.ConnectionError("offline")
    assert eligibility.refresh() == newRules


def testRefreshNothingParsed(monkeypatch, tempDb, page):
    """With no version ever parsed, a failed parse gives None (the app then hides eligibility)."""
    monkeypatch.setattr(eligibility, "parseTable", lambda _text: None)
    assert eligibility.refresh() is None
    page.error = requests.ConnectionError("offline")
    assert eligibility.refresh() is None
