"""Unit tests for schoolBus, on real OPT rows for P.S. 9 (site 13009) fetched once and kept in DataFiles/testData/."""
import json
import os

import pytest

import db
import schoolBus

TEST_DATA = os.path.join(os.path.dirname(db.DBPATH), "testData")
YEAR = "2025-2026"
SITE = "13009"  # P.S. 9, Brooklyn (DBN 13K009)


@pytest.fixture(scope="module")
def sample(tmp_path_factory):
    """P.S. 9's route pairs, the service types of those routes, and the delay rows naming it, for YEAR."""
    infilepath = os.path.join(TEST_DATA, f"opt-{SITE}.json")
    if not os.path.exists(infilepath):
        realDb, db.DBPATH = db.DBPATH, str(tmp_path_factory.mktemp("opt") / "fetch.db")  # retrying fetches, rows kept as-is
        pairs = schoolBus.query(schoolBus.SITE_ROUTES, "pairs", list, {"school_year": YEAR, "opt_code": SITE})
        routes = schoolBus.query(schoolBus.ROUTES, "routes", list,
                                 {"$where": f"school_year = '{YEAR}' AND route_number IN "
                                            f"({', '.join(repr(p['route_number']) for p in pairs)})"})
        delays = schoolBus.query(schoolBus.DELAYS, "delays", list,
                                 {"$where": f"school_year = '{YEAR}' AND schools_serviced LIKE '%{SITE}%'"})
        db.DBPATH = realDb
        os.makedirs(TEST_DATA, exist_ok=True)
        with open(infilepath, "w") as outfile:
            json.dump({"pairs": pairs, "routes": routes, "delays": delays}, outfile)
    with open(infilepath) as infile:
        return json.load(infile)


def testOptCode():
    """The site code is the DBN without its borough letter, with the district zero-padded."""
    assert schoolBus.optCode({"district": "13", "locationCode": "K009"}) == SITE
    assert schoolBus.optCode({"district": "2", "locationCode": "M001"}) == "02001"


def testRoutesBySite(sample):
    """Only stop-to-school routes are kept, once each, sorted; door-to-door routes are dropped."""
    general = {r["route_number"] for r in sample["routes"] if r["service_type"].startswith("S2S")}
    doorToDoor = {r["route_number"] for r in sample["routes"] if r["service_type"] == "D2D"}
    routes = schoolBus.routesBySite([[p["opt_code"], p["route_number"]] for p in sample["pairs"]], general)
    assert routes[SITE] == sorted(general) and general and doorToDoor and not doorToDoor & set(routes[SITE])


def testCountBySchool(sample):
    """Every incident counts once for each school on its run; rows without schools are skipped."""
    counts = schoolBus.countBySchool(sample["delays"] + [{"schools_serviced": f"{SITE}, 99999"}, {}])
    assert counts[SITE] == len(sample["delays"]) + 1 and counts["99999"] == 1 and "" not in counts
