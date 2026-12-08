"""NYPD precinct station houses: the NYPD's own precinct list (name, phone, address), each address geocoded through GeoSearch."""
import re

import db
import eligibility
import geocode

URL = "https://www.nyc.gov/site/nypd/bureaus/patrol/precincts-landing.page"  # one table: borough subheads, then precinct rows


def cleanAddress(address):
    """Make an NYPD address geocodable: drop fractions ("19 1/2 Pitt") and zero-pad Queens house numbers ("64-2" -> "64-02")."""
    return re.sub(r"\b(\d+)-(\d)\b", r"\g<1>-0\2", re.sub(r" \d+/\d+", "", address))


def parsePage(page):
    """
    Read the precincts off the NYPD's precinct page.
    :param page: str. HTML of the page at URL
    :return: list of dict. name, phone, address and borough of each precinct, in page order
    """
    answer, borough = [], None
    for row in eligibility.tableText(page).split("\n")[1:]:  # header row skipped
        cells = row.split(" | ")
        if len(cells) == 1:
            borough = cells[0]  # a borough subhead row
            continue
        answer.append({"name": cells[0], "phone": cells[1], "address": cells[2], "borough": borough})
    return answer


def precincts():
    """Every precinct on the NYPD's page (downloaded once, then cached), without coordinates."""
    return parsePage(db.cachedGet("police:precincts", URL, text=True))


def locate(precinct):
    """
    Add coordinates to a precinct, geocoding its address, or its name when GeoSearch doesn't know the address (Central
    Park's "86th St & Transverse Road" is found as "Central Park Precinct").
    :param precinct: dict. a precinct from parsePage
    :return: dict. the precinct with lat and lon added, or None if neither address nor name is found
    """
    found = geocode.geocode(f"{cleanAddress(precinct['address'])}, {precinct['borough']}, NY")
    found = found if found is not None else geocode.geocode(f"{precinct['name']}, {precinct['borough']}")
    return {**precinct, "lat": found["lat"], "lon": found["lon"]} if found is not None else None
