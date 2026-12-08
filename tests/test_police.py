"""Unit tests for police, on the real NYPD precinct page saved once to DataFiles/testData/; GeoSearch is stubbed."""
import os

import requests

import db
import geocode
import police

TEST_DATA = os.path.join(os.path.dirname(db.DBPATH), "testData")  # never cleared by the app's Refresh button
BOROUGHS = {"Manhattan": 22, "Bronx": 12, "Brooklyn": 23, "Queens": 17, "Staten Island": 4}  # precincts listed, as of 2026-12


def samplePage():
    """HTML of the NYPD precinct page, downloaded the first time only."""
    infilepath = os.path.join(TEST_DATA, "nypd-precincts.html")
    if not os.path.exists(infilepath):
        response = requests.get(police.URL, headers=db.HEADERS, timeout=db.TIMEOUT)
        response.raise_for_status()
        os.makedirs(TEST_DATA, exist_ok=True)
        with open(infilepath, "w") as outfile:
            outfile.write(response.text)
    with open(infilepath) as infile:
        return infile.read()


def testParsePage():
    """Every precinct row is read with its borough (from the subhead rows above it), phone and address."""
    precincts = police.parsePage(samplePage())
    assert {b: sum(p["borough"] == b for p in precincts) for b in BOROUGHS} == BOROUGHS
    assert precincts[0] == {"name": "1st Precinct", "phone": "212-334-0611", "address": "16 Ericsson Place",
                            "borough": "Manhattan"}
    assert all(p["name"].endswith("Precinct") and p["address"] for p in precincts)


def testCleanAddress():
    """Fractions are dropped and single-digit Queens house-number suffixes zero-padded; other addresses are untouched."""
    assert police.cleanAddress("19 1/2 Pitt Street") == "19 Pitt Street"
    assert police.cleanAddress("64-2 Catalpa Avenue") == "64-02 Catalpa Avenue"
    assert police.cleanAddress("92-24 Rockaway Beach Boulevard") == "92-24 Rockaway Beach Boulevard"
    assert police.cleanAddress("2271-89 8th Avenue") == "2271-89 8th Avenue"


def testLocate(monkeypatch):
    """The address is geocoded first, the precinct's name when the address isn't found; None when neither is."""
    known = {"16 Ericsson Place, Manhattan, NY": {"lat": 40.72, "lon": -74.01},
             "Central Park Precinct, Manhattan": {"lat": 40.78, "lon": -73.97}}
    monkeypatch.setattr(geocode, "geocode", known.get)
    first, park = [p for p in police.parsePage(samplePage()) if p["name"] in {"1st Precinct", "Central Park Precinct"}]
    assert police.locate(first) == {**first, "lat": 40.72, "lon": -74.01}
    assert police.locate(park) == {**park, "lat": 40.78, "lon": -73.97}  # "86th St & Transverse Road" isn't an address
    assert police.locate({**first, "name": "Nowhere Precinct", "address": "1 Nowhere Street"}) is None
