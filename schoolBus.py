"""
Yellow school bus service from the NYC Office of Pupil Transportation (OPT) open data: which schools get stop-to-school
buses, their route numbers, and how often those buses were late or broke down. Route paths and stops are not published.
"""
import collections
import json

import db

SODA = "https://data.cityofnewyork.us/resource/"  # NYC Open Data (Socrata) query API
SITES = "hg3c-2jsy"  # Transportation Sites: every site OPT serves and its kinds of service
SITE_ROUTES = "fgqh-vfzz"  # Routes by Transportation Sites: site code -> route numbers
ROUTES = "8yac-vygm"  # Routes: route number -> service type (S2S AM/PM = stop-to-school, D2D = special-ed door-to-door)
DELAYS = "ez4e-fazm"  # Bus Breakdown and Delays: one row per incident, with the site codes of the run's schools
LIMIT = 500_000  # rows per query, above any dataset's rows for one school year


def query(dataset, key, process, params):
    """
    Rows of one dataset, reduced by process and cached under key until the cache is refreshed.
    :param dataset: str. Socrata dataset id
    :param key: str. cache key, unique per query
    :param process: function. turns the list of row dicts into the JSON-serialisable value to cache
    :param params: dict. SoQL parameters ($select, $where, ...)
    :return: whatever process returns for the rows
    """
    return db.cachedGet(f"opt:{key}", f"{SODA}{dataset}.json",
                        params = {"$limit": LIMIT, **params},
                        parse = lambda content: process(json.loads(content)),
                        )


def optCode(school):
    """A directory school's OPT site code: its DBN without the borough letter (13K009 -> 13009)."""
    return f"{school['district'].zfill(2)}{school['locationCode'][1:]}"


def latestYear():
    """The newest school year (e.g. 2025-2026) in the route data."""
    return query(SITE_ROUTES, "year", lambda rows: rows[0]["school_year"],
                 {"$select": "school_year", "$order": "school_year DESC", "$limit": 1})


def stopToSchool(year):
    """Site codes of the schools that get stop-to-school yellow bus service in a school year."""
    return set(query(SITES, f"stopToSchool:{year}", lambda rows: sorted(r["opt_code"] for r in rows),
                     {"$select": "opt_code", "$where": f"school_year = '{year}' AND stop_to_school_service = 'Yes'"}))


def routesBySite(pairs, general):
    """Site code -> sorted route numbers, from (site code, route number) pairs, keeping only the routes in general."""
    answer = {}
    for code, route in pairs:
        if route in general:
            answer.setdefault(code, set()).add(route)
    return {code: sorted(routes) for code, routes in answer.items()}


def routes(year):
    """Site code -> numbers of the stop-to-school (general-education) routes serving it in a school year."""
    general = set(query(ROUTES, f"stopToSchoolRoutes:{year}", lambda rows: sorted({r["route_number"] for r in rows}),
                        {"$select": "route_number", "$where": f"school_year = '{year}' AND service_type LIKE 'S2S%'"}))
    pairs = query(SITE_ROUTES, f"siteRoutes:{year}", lambda rows: [[r["opt_code"], r["route_number"]] for r in rows],
                  {"$select": "opt_code, route_number", "$where": f"school_year = '{year}'"})
    return routesBySite(pairs, general)


def countBySchool(rows):
    """Site code -> number of incidents, from incident rows listing their schools' codes comma-separated."""
    return collections.Counter(code.strip() for r in rows for code in r.get("schools_serviced", "").split(",") if code.strip())


def delays(year):
    """Site code -> delays and breakdowns logged on general-education morning and afternoon runs in a school year."""
    return query(DELAYS, f"delays:{year}", countBySchool,
                 {"$select": "schools_serviced", "$where": f"school_year = '{year}' AND run_type LIKE 'General Ed % Run'"})
