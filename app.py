"""Streamlit app: find NYC public and charter schools around an address and rank them into tiers from their Snapshots."""
import concurrent.futures
import datetime
import html
import logging
import math
import pickle
import subprocess
import sys
import time
import urllib.parse

import pydeck as pdk
import requests
import shapely
import shapely.geometry
import streamlit as st
import streamlit_searchbox

import classSize
import constituents
import crashes
import crime
import db
import eligibility
import geocode
import geometry
import police
import ranking
import refresh
import schoolBus
import schoolSearch
import snapshot
import speedCameras
import transit

SCHOOL_TYPES = {"DOE": "DOE", "Charter": "Charter", "District 75": "D75", "Transfer": "Transfer",  # checkbox -> type code
                "Pre-K Center": "PKC", "Community Early-Ed (NYCEEC)": "NYCEEC"}
DEFAULT_TYPES = {"DOE", "Charter", "Pre-K Center"}
GRADE_BANDS = {"EL (EarlyLearn, infant–toddler)": ["EL"], "3K": ["3K"], "Pre-K": ["PK"], "K": ["0K"],  # checkbox -> codes
               "Grades 1–5": ["01", "02", "03", "04", "05"], "Grades 6–8": ["06", "07", "08"],
               "Grades 9–12": ["09", "10", "11", "12"], "SE (special-education seats)": ["SE"]}
CLASS_SIZE_KINDS = {"K": "homeroom", "Grades 1–5": "homeroom",  # bands in the class size report -> classes counted
                    "Grades 6–8": "core subjects", "Grades 9–12": "core subjects"}
NOT_IN_CLASS_SIZE = {"Charter": "charter schools aren't in it", "D75": "District 75 schools aren't in it"}  # type -> why
BAND_LEVEL = {"Grades 6–8": "middle", "Grades 9–12": "high", "SE (special-education seats)": None}  # others: elementary
LEVEL_COLORS = {"elementary": [230, 120, 20], "middle": [130, 60, 180], "high": [0, 140, 140]}
TIER_RAMP = [[0, 104, 55], [102, 189, 99], [255, 255, 191], [253, 174, 97], [215, 48, 39]]  # best -> worst, evenly spaced
TIER_COUNT = 7  # distinct tier colours; deeper tiers share the last
UNRANKED_COLOR = [150, 150, 150]
NO_SNAPSHOT_TYPES = {"PKC", "NYCEEC"}  # directory types that never get a School Quality Snapshot
HOME_SHAPE = ("<path d='M12 3 2 12h3v8h5v-6h4v6h5v-8h3z' fill='black' stroke='white' stroke-width='1.5'"  # black house,
              " stroke-linejoin='round'/>")  # white outline
STOP_OUTLINE = "fill='white' stroke='rgb(60,60,60)' stroke-width='2.5' stroke-linejoin='round'"  # apart from school dots
STOP_SHAPES = {"subway": f"<path d='M12 3 22 20H2z' {STOP_OUTLINE}/>",  # triangle
               "bus": f"<rect x='4' y='4' width='16' height='16' {STOP_OUTLINE}/>"}  # square
POLICE_SHAPE = ("<path d='M12 2 4 5v6c0 5 3.4 9.4 8 11 4.6-1.6 8-6 8-11V5z' fill='rgb(20,50,140)' stroke='white'"  # navy shield,
                " stroke-width='1.5' stroke-linejoin='round'/>")  # white outline
POLICE_SIZE = 20  # icon pixels
CRASH_RAMP = [[255, 150, 0], [210, 0, 0], [0, 0, 0]]  # orange -> red -> black: one crash (or ticket) -> the pool's highest
CRASH_SIZE = 22  # icon pixels
KEY_STEPS = 5  # counts shown in a colour key under the map
CAMERA_SIZE = 24  # icon pixels
DISTRICT_COUNTIES = {**dict.fromkeys(range(1, 7), "MN"), **dict.fromkeys(range(7, 13), "BX"),  # school district -> borough
                     **dict.fromkeys([*range(13, 24), 32], "BK"), **dict.fromkeys(range(24, 31), "QN"), 31: "ST"}
CRIME_COLORS = [[215, 25, 28], [250, 140, 0]]  # felonies red, misdemeanors orange (crime.CATEGORIES order)
CRIME_BAR_SIZE = 120  # icon pixels; a full-height bar (the pool's highest count) is half of it
DEFAULT_CRASH_MONTHS = 12
SORT_METRICS = {ranking.SCHOOL: "School metrics (Snapshot)", "teachers": "Teachers (school-wide)",  # sort order cards, in
                "enrollment": "Enrollment (selected grades)",  # their default order
                "classSize": "Class size (homeroom / core subjects)",
                "transit": f"Transit lines within {transit.WALK:,} m", "yellowBus": "Yellow-bus routes",
                "police": f"Police station houses within {crime.RADIUS} m",
                "speedCameras": f"Speed cameras within {crime.RADIUS} m",
                "crashes": f"Pedestrian crashes within {crime.RADIUS} m",
                "felonies": f"Felonies within {crime.RADIUS} m", "misdemeanors": f"Misdemeanors within {crime.RADIUS} m"}
HIGHER_BETTER = {ranking.SCHOOL, "teachers", "transit", "yellowBus", "police", "speedCameras"}  # default directions; others lower
BUCKETED = {"crashes", "felonies", "misdemeanors"}  # sort metrics with a bucket slider
MAX_COUNT_BUCKET = 10  # widest bucket of a counted sort metric, in counts
SORT_CRIMES = ["felonies", "misdemeanors"]  # sort metrics of crime.nearby's counts, in their order
DIRECTIONS = {False: "↓ Lower better", True: "↑ Higher better"}  # higher is better -> its option's text
NEAR_LABELS = {"police": "police station houses", "speedCameras": "speed cameras", "crashes": "pedestrian crashes",  # on cards,
               "felonies": "felonies", "misdemeanors": "misdemeanors"}  # the sort metrics counted within crime.RADIUS
SORT_STATUS = {"loading": "loading, not used yet", "failed": "couldn't load, not used"}  # sort metrics left out, and why
SHORT_LABELS = {"val_prof_pct_ela_all": "ELA proficiency", "val_prof_pct_mth_all": "Math proficiency",  # headline names
                "val_grad_pct_4_all": "4-year graduation", "val_ccr_4yr_all": "College & career readiness",
                "val_attendance_k8_all": "Attendance", "val_attendance_hs_all": "Attendance",
                "val_attendance_k3_all": "Attendance",
                "val_ord_standard_ela": "ELA growth percentile", "val_ord_standard_math": "Math growth percentile",
                "subcat_pp_ip_ile": "Instruction survey (% positive)"}
HEADLINE = list(SHORT_LABELS)  # default tooltip metrics
SHORT_LENGTH = 40  # other labels are cut at a word boundary to about this many characters
NYC_VIEW = pdk.ViewState(latitude=40.73, longitude=-73.84, zoom=11.4)  # all five boroughs
TOOLTIP_HTML = "<b>{name}</b><div style='white-space:pre-line'>{body}</div>"  # markup only here: values get escaped
TOOLTIP = {"html": TOOLTIP_HTML, "style": {"maxWidth": "420px", "fontSize": "12px"}}  # every map's hover pop-up
TABS_KEY = "schoolTabs"  # session key of the selected tab's label
SCHOOL_KINDS = {"ES": "elementary schools", "MS": "middle schools", "HS": "high schools",  # tab -> its schools, in tooltips
                "HST": "transfer high schools", "EC": "early childhood schools", "D75": "District 75 schools",
                "Unranked": "unranked schools"}
TOOLTIP_RULE = "─" * 40  # separates the schools sharing one map point (values are escaped, so no <hr>)
TIER_HEIGHT = 700  # px; a tier's cards scroll inside this
TIER_TARGET = 5  # default largest Tier 1 before a smaller one is suggested
ON_OFF = {True: "on", False: "off"}  # a toggle's state, in the Tier 1 suggestion's text
TIER_POLL = "2s"  # how often a running Tier 1 search is checked
COMPARE_COLORS = ["#257de0", "#f47230", "#00b894", "#f2a600",  # fixed categorical order (CVD-validated reference palette)
                  "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]  # ...which also caps a comparison at 8 schools
DISTRICT_COLORS = [[int(c[i:i + 2], 16) for i in (1, 3, 5)] for c in COMPARE_COLORS]  # same palette as RGB, for district borders
COLOR_TOLERANCE = 100  # m; districts this close get different colours (the neighbour-tolerance slider's maximum)
TRANSIT_LABELS = {"subway": "subway lines", "bus": "bus routes"}  # transit mode -> sidebar toggle wording
STOP_SIZE = {"subway": 16, "bus": 11}  # icon pixels: stations stand out from bus stops
ROUTE_WIDTH = {"subway": 7, "bus": 2}  # pixels: thin bus lines drawn over thick subway lines keep both visible
METERS_PER_MILE = 1609.344
WORKERS = 4  # parallel HTTP requests on a cache miss; modest to stay polite to the city's servers
LOCATE_CSS = """
button { font: inherit; color: inherit; background: transparent; width: 100%; min-height: 2.5rem; white-space: nowrap;
         border: 1px solid color-mix(in srgb, currentColor 20%, transparent); border-radius: 0.5rem; cursor: pointer; }
button:hover:enabled { border-color: #ff4b4b; color: #ff4b4b; }
button:disabled { opacity: 0.4; cursor: not-allowed; }
"""  # mimics Streamlit's default secondary button
LOCATE_JS = """
export default function({ parentElement, setTriggerValue }) {
    const button = parentElement.querySelector("button");
    const enable = (on, why) => { button.disabled = !on; button.title = why; };
    if (!window.isSecureContext || !navigator.geolocation) {  // browsers only share location over HTTPS or on localhost
        return enable(false, "Location needs an HTTPS connection");
    }
    enable(true, "Use my current location as the address");
    navigator.permissions?.query({ name: "geolocation" }).then((status) => {  // grey out while the user has blocked location
        const update = () => status.state === "denied"
            ? enable(false, "Location access is blocked in your browser settings")
            : enable(true, "Use my current location as the address");
        update();
        status.onchange = update;
    });
    button.onclick = () => {
        button.disabled = true;  // until the browser answers
        navigator.geolocation.getCurrentPosition(
            (p) => { button.disabled = false; setTriggerValue("position", { lat: p.coords.latitude, lon: p.coords.longitude }); },
            (e) => { button.disabled = false; setTriggerValue("error", e.message); },
            { enableHighAccuracy: true, timeout: 15000 },
        );
    };
}
"""  # sends the browser's position (or its error message) to Python once per click
locateButton = st.components.v2.component("locateButton",  # "📍 Use my location" button; result.position / result.error
                                          html = "<button disabled>📍 Use my location</button>",
                                          css = LOCATE_CSS,
                                          js = LOCATE_JS,
                                          )


def rampColor(anchors, t):
    """RGB colour at position t in [0, 1] along evenly spaced RGB anchors, interpolated linearly."""
    i = min(int(t * (len(anchors) - 1)), len(anchors) - 2)  # segment containing t
    f = t * (len(anchors) - 1) - i  # fraction of the way along that segment
    return [round(a + (b - a) * f) for a, b in zip(anchors[i], anchors[i + 1])]


def svgIcon(shape):
    """IconLayer icon, anchored at its centre, from the markup of a shape drawn in a 24×24 box."""
    svg = f"<svg xmlns='http://www.w3.org/2000/svg' width='64' height='64' viewBox='0 0 24 24'>{shape}</svg>"
    return {"url": f"data:image/svg+xml;charset=utf-8,{urllib.parse.quote(svg)}", "width": 64, "height": 64, "anchorY": 32}


def legendKey(color, label):
    """One coloured dot and its label in a colour key under the map."""
    return f"<span style='color:rgb({','.join(map(str, color))})'>●</span> {label}"


HOME_ICON = svgIcon(HOME_SHAPE)  # the searched address
STOP_ICONS = {mode: svgIcon(shape) for mode, shape in STOP_SHAPES.items()}
POLICE_ICON = svgIcon(POLICE_SHAPE)  # a precinct station house
TIER_COLORS = [rampColor(TIER_RAMP, math.log(n) / math.log(TIER_COUNT))  # log spacing: widest colour gaps between the best tiers
               for n in range(1, TIER_COUNT + 1)]
TIER_LEGEND = " ".join([legendKey(c, f"Tier {n}{'+' if n == TIER_COUNT else ''}")  # map key
                        for n, c in enumerate(TIER_COLORS, 1)]
                       + [legendKey(UNRANKED_COLOR, "Unranked")])


@st.cache_resource(show_spinner="Loading district and zone boundaries…")
def loadLayers():
    """Load every polygon layer once: GeoJSON features, shapely shapes, and for zones the district each lies in."""
    answer = {layer: {"features": schoolSearch.polygons(layer)} for layer in schoolSearch.LAYERS}
    for layer in answer.values():
        layer["shapes"] = geometry.toShapes(layer["features"])
    districts = answer["district"]
    districts["numbers"] = [int(f["properties"]["SCHOOLDIST"]) for f in districts["features"]]
    districts["colors"] = districtColors(districts["shapes"], districts["numbers"])
    for level in LEVEL_COLORS:
        answer[level]["districts"] = geometry.districtOf(answer[level]["shapes"], districts["shapes"], districts["numbers"])
    return answer


def districtColors(shapes, numbers):
    """
    Colour the districts so that no two bordering ones share a colour: greedy colouring in district order, which needs
    only a handful of colours on a map like NYC's.
    :param shapes: list of shapely geometries. district polygons (a district may have several)
    :param numbers: list of int. the district number of each polygon
    :return: dict of int -> list of int. district number -> RGB colour
    """
    answer = {}
    for n in sorted(set(numbers)):
        shape = shapely.union_all([s for s, m in zip(shapes, numbers) if m == n])
        taken = {answer.get(numbers[i]) for i in geometry.neighbors(shapes, shape, COLOR_TOLERANCE)}  # None: not coloured yet
        answer[n] = next(c for c in range(len(DISTRICT_COLORS)) if c not in taken)
    return {n: DISTRICT_COLORS[c] for n, c in answer.items()}


@st.cache_resource(show_spinner="Loading MTA routes (the first time downloads and reads the MTA's schedules, up to a minute)…")
def loadTransit(mode):
    """Every route (with its shapely shape) and stop of one transit mode, built once per session."""
    return transit.network(mode)


@st.cache_resource(show_spinner="Locating NYPD precinct station houses…")
def loadPolice():
    """Every NYPD precinct station house with its coordinates, built once per session; unlocatable ones are left out."""
    return [p for p in parallel(police.locate, police.precincts()) if p is not None]


@st.cache_resource(show_spinner="Loading NYPD precinct boundaries…")
def loadPrecinctShapes():
    """Every NYPD precinct's boundary, by precinct number, built once per session."""
    return police.boundaries()


@st.cache_resource(ttl="1d", show_spinner="Loading pedestrian crashes (the first time each day downloads the city's data)…")
def loadCrashes(today):
    """Every pedestrian crash of the last crashes.MAX_MONTHS months up to today, citywide; kept for the day."""
    return crashes.recent(today)


@st.cache_resource(ttl="1d", show_spinner="Loading crimes reported this year (the first time each day downloads NYPD data)…")
def loadCrime(today):
    """
    This year's felonies and misdemeanors by location, citywide, with their spatial index and the most of each reported near
    any school in the directory (the top of the bar scale); kept for the day.
    :param today: datetime.date. the day the data is for
    :return: dict with locations, tree and most ([felonies, misdemeanors])
    """
    locations = crime.points(today)
    tree = crime.index(locations)
    places = {schoolSearch.mercatorToLatLon(s["x"], s["y"]) for s in loadDirectory()}  # directory points: no geocoding needed
    counts = [crime.nearby(locations, tree, lat, lon) for lat, lon in places]
    return {"locations": locations, "tree": tree, "most": crime.most(counts)}


def pointIndex(points):
    """Points (sequences starting with lat, lon) with their spatial index, for geometry.near."""
    return {"points": points, "tree": geometry.index(points)}


@st.cache_resource(show_spinner="Indexing MTA stops…")
def loadStopIndex():
    """Every subway station and bus stop as [lat, lon, names of the lines calling there], indexed; built once per session."""
    networks = [loadTransit(m) for m in TRANSIT_LABELS]
    routes, stops = ({i: x for n in networks for i, x in n[part].items()} for part in ("routes", "stops"))
    return pointIndex([[stops[s]["lat"], stops[s]["lon"], {routes[i]["name"] for i in served}]
                       for s, served in transit.routesByStop(routes).items()])


@st.cache_resource(show_spinner=False)
def loadPoliceIndex():
    """Every located NYPD precinct station house's point, indexed; built once per session."""
    return pointIndex([[p["lat"], p["lon"]] for p in loadPolice()])


@st.cache_resource(ttl="1d", show_spinner=False)
def loadCrashIndex(today, months):
    """The point of every pedestrian crash in the last months up to today, citywide, indexed; kept for the day."""
    start = crashes.since(months, today)
    return pointIndex([[c["lat"], c["lon"]] for c in loadCrashes(today) if c["date"] >= start])


@st.cache_resource(ttl="1d")
def loadCrashMax(today, months):
    """The most pedestrian crashes at any one place citywide in the last months up to today: the top of the colour scale."""
    return crashes.most(crashes.places(loadCrashes(today), months, today))


@st.cache_resource(ttl="1d", show_spinner="Loading school bus data (the first time takes about a minute)…")
def loadSchoolBus():
    """
    School-bus data, reloaded daily: eligibility rules (the city's table, re-parsed by Claude when it changes) and, for
    the newest school year, stop-to-school schools, their routes and their logged delays (OPT open data).
    :return: dict with rules (list or None) and, unless the OPT data couldn't be read, year, stopToSchool, routes, delays
    """
    answer = {"rules": eligibility.refresh()}
    try:
        year = schoolBus.latestYear()
        answer |= {"year": year, "stopToSchool": schoolBus.stopToSchool(year), "routes": schoolBus.routes(year),
                   "delays": schoolBus.delays(year)}
    except requests.RequestException as e:  # route and delay lines stay hidden until the next daily reload
        logging.warning(f"School bus data not loaded: {e = }")
    return answer


def busLines(school, codes, bus, home):
    """
    Text lines on a school's yellow-bus service: its stop-to-school routes and logged delays (OPT data), and the
    estimated eligibility of each selected grade it serves, at the straight-line distance from home.
    :param school: dict. directory record with district, locationCode, gradeSet, lat and lon
    :param codes: set of str. grade codes of the selected bands
    :param bus: dict. from loadSchoolBus
    :param home: (float, float). the address's (lat, lon)
    :return: list of str
    """
    answer = []
    code = schoolBus.optCode(school)
    if "year" in bus and code not in bus["stopToSchool"]:
        answer.append(f"🚌 No stop-to-school yellow bus listed ({bus['year']})")
    elif "year" in bus:
        routes = bus["routes"].get(code, [])
        answer += [(f"🚌 {len(routes)} yellow bus route{'s' if len(routes) != 1 else ''} ({bus['year']}): {', '.join(routes)}"
                    if routes else f"🚌 Yellow bus service ({bus['year']}): route numbers not published"),
                   f"⏱️ {bus['delays'].get(code, 0)} general-ed bus delays or breakdowns logged ({bus['year']})"]
    if bus["rules"] is None:
        return answer  # no eligibility table was ever parsed
    miles = geometry.meters(*home, school["lat"], school["lon"]) / METERS_PER_MILE
    runs = []  # [first grade, last grade, service] over consecutive grades sharing a service
    for grade in sorted(0 if c == "0K" else int(c) for c in codes & school["gradeSet"] if c == "0K" or c.isdigit()):
        service = eligibility.service(bus["rules"], grade, miles)
        if runs and runs[-1][1] == grade - 1 and runs[-1][2] == service:
            runs[-1][1] = grade
            continue
        runs.append([grade, grade, service])
    runs = [(first, last, service) for first, last, service in runs if service is not None]
    answer += [f"Bus eligibility at {miles:.2f} mi (straight line, estimated):"] if runs else []
    return answer + [f"{'K' if first == 0 else first}{f'–{last}' if last != first else ''}: {eligibility.SERVICES[service]}"
                     for first, last, service in runs]


@st.cache_resource(ttl="1d", show_spinner="Loading class sizes (the first time downloads the DOE's latest class size report)…")
def loadClassSize(today):
    """The newest DOE class size report (label and per-school rows), re-checked daily; None if it couldn't be downloaded."""
    try:
        return classSize.latest(today)
    except requests.RequestException as e:  # class size lines stay hidden until the next daily reload
        logging.warning(f"Class size report not loaded: {e = }")
        return None


@st.cache_resource(ttl="1d", show_spinner="Loading enrollment and teacher counts (the first time downloads two DOE reports)…")
def loadConstituents(today):
    """The newest DOE enrollment and teacher counts per school, re-checked daily; None if they couldn't be downloaded."""
    try:
        return constituents.latest(today)
    except requests.RequestException as e:  # count lines stay hidden until the next daily reload
        logging.warning(f"Enrollment and teacher counts not loaded: {e = }")
        return None


def constituentLines(school, bands, counts):
    """
    Lines on a school's enrollment in the selected grade bands it serves (the total, then each band's when there are several)
    and its school-wide teacher count (the staff report doesn't break teachers out by grade), each from its newest DOE report
    and labelled with its school year.
    :param school: dict. directory record with locationCode and gradeSet
    :param bands: list of str. selected grade bands (keys of GRADE_BANDS); EL and SE, which the enrollment report doesn't
                  count, are left out
    :param counts: dict or None. from loadConstituents
    :return: list of str. none when the reports weren't loaded or neither lists the school (charters have no teacher count)
    """
    if counts is None:
        return []
    teachers, perBand = teacherCount(school, counts), bandEnrollment(school, bands, counts)
    years = {n: c["year"].replace("-", "–") for n, c in counts.items()}
    answer = [f"🧑‍🏫 {teachers:,} teachers school-wide ({years['teachers']})"] if teachers is not None else []
    if not perBand:
        return answer
    if len(perBand) == 1:
        band, students = next(iter(perBand.items()))
        return [f"🎒 {students:,} students in {band} ({years['students']})"] + answer
    return [f"🎒 {sum(perBand.values()):,} students in the selected grades ({years['students']}): "
            f"{' · '.join(f'{n:,} in {b}' for b, n in perBand.items())}"] + answer


def teacherCount(school, counts):
    """A school's school-wide teacher count from the staff report (counts, from loadConstituents); None if it isn't listed."""
    found = counts["teachers"]["schools"].get(school["locationCode"])
    return found["all"] if found is not None else None


def bandEnrollment(school, bands, counts):
    """
    A school's students in each selected grade band it serves, from the enrollment report.
    :param school: dict. directory record with locationCode and gradeSet
    :param bands: list of str. selected grade bands; those the report doesn't count (EL, SE) are left out
    :param counts: dict. from loadConstituents
    :return: dict of band -> students; empty when the report doesn't list the school or it serves no counted band
    """
    students = counts["students"]["schools"].get(school["locationCode"])
    served = [b for b in bands if set(GRADE_BANDS[b]) & school["gradeSet"] & set(constituents.GRADES)]
    return {b: sum(students[c] for c in GRADE_BANDS[b]) for b in served} if students is not None else {}


def enrollment(school, bands, counts):
    """A school's students in the selected grade bands it serves (see bandEnrollment); None if the report has none."""
    perBand = bandEnrollment(school, bands, counts)
    return sum(perBand.values()) if perBand else None


def classSizeCodes(school, bands):
    """Grade codes of the selected bands in the class size report that the school serves."""
    return {c for b in bands if b in CLASS_SIZE_KINDS and set(GRADE_BANDS[b]) & school["gradeSet"] for c in GRADE_BANDS[b]}


def yellowBusRoutes(school, bus):
    """A school's stop-to-school yellow-bus routes (bus, from loadSchoolBus): 0 if it has no such bus, None if unpublished."""
    code = schoolBus.optCode(school)
    if code not in bus["stopToSchool"]:
        return 0
    routes = bus["routes"].get(code, [])
    return len(routes) if routes else None


def programSpan(program):
    """HTML of a class size report program's name, explained in its hover title (e.g. ICT -> Integrated Co-Teaching ...)."""
    return f"<span title='{html.escape(classSize.describe(program))}'>{html.escape(program)}</span>"


def classSizeLines(school, bands, sizes, markup=False):
    """
    Text lines on a school's average class sizes in each selected grade band it serves, one figure per program, from the
    DOE's class size report: homeroom classes for K-5, core-subject classes for 6-8 and 9-12.
    :param school: dict. directory record with type, locationCode and gradeSet
    :param bands: list of str. selected grade bands (keys of GRADE_BANDS)
    :param sizes: dict or None. from loadClassSize
    :param markup: bool. True explains each program name on hover (HTML, for st.caption with unsafe_allow_html); False gives
                   plain text (the map tooltip escapes HTML)
    :return: list of str. none when the report wasn't loaded or the school serves no selected K-12 band
    """
    served = [b for b in bands if b in CLASS_SIZE_KINDS and set(GRADE_BANDS[b]) & school["gradeSet"]]
    if sizes is None or not served:
        return []
    rows = sizes["schools"].get(school["locationCode"], [])
    found = [(b, classSize.averages(rows, set(GRADE_BANDS[b]))) for b in served]
    if {c for b in served for c in GRADE_BANDS[b]} & classSize.COMBINED_GRADES:  # special classes: reported for K-8 as a whole
        found.append(("Special classes, K–8 combined", classSize.averages(rows, {classSize.COMBINED})))
    label = programSpan if markup else str
    lines = [f"{b} ({CLASS_SIZE_KINDS.get(b, 'homeroom')}): {' · '.join(f'{label(p)} {a:.1f} ({c})' for p, a, c in averages)}"
             for b, averages in found if averages]
    if not lines:
        why = NOT_IN_CLASS_SIZE.get(school["type"])
        return [f"👥 No class sizes for the selected grades in the {sizes['label']} report{f' ({why})' if why else ''}"]
    hint = "; hover a program for what it means" if markup else ""
    return [f"👥 Average students per class, by program (number of classes in brackets; {sizes['label']} report{hint}):"] + lines


def schoolCaptions(school):
    """
    Caption lines under a school card's title: its yellow-bus service, its enrollment and teacher counts, then its class sizes
    (programs explained on hover).
    """
    if school["bus"]:
        st.caption("  \n".join(school["bus"]))  # markdown line breaks
    if school["constituents"]:
        st.caption("  \n".join(school["constituents"]))
    if school["classSizeHtml"]:
        st.caption("  \n".join(school["classSizeHtml"]), unsafe_allow_html=True)


@st.cache_data(show_spinner="Loading the school directory…")
def loadDirectory():
    """Return every school in the schoolsearch.schools.nyc directory."""
    return schoolSearch.schools()


@st.cache_data(show_spinner=False)
def loadSnapshotMeta(year):
    """
    Return the Snapshot index grouped by location code (e.g. K289 -> its rows), the metric definitions per layout, and the
    location codes in next year's index (published ahead of its embargoed reports, so it names schools whose first report is due).
    """
    index = {}
    for row in snapshot.schoolIndex(year):
        index.setdefault(row["dbn"][2:], []).append(row)
    upcoming = snapshot.schoolIndex(year + 1)  # None until next year's index is published
    return index, snapshot.metricDefinitions(year), {r["dbn"][2:] for r in upcoming} if upcoming is not None else set()


def hasSchool(feature):
    """True for zones that belong to a school (zones with a blank DBN are parks or 'citywide choice' areas)."""
    dbn = feature["properties"].get("DBN")
    return dbn is not None and dbn.strip() != ""


def byDistrict(items, numbers):
    """Return the items (district features or shapes, in layer order) whose district number is in numbers."""
    return [item for item, n in zip(items, loadLayers()["district"]["numbers"]) if n in numbers]


def findArea(lat, lon, tolerance, levels, includeNeighbors=False):
    """
    Locate the address's district and zones and their neighbours.
    :param lat: float. address latitude
    :param lon: float. address longitude
    :param tolerance: float. metres two boundaries may be apart and still count as touching
    :param levels: set of str. zone levels to resolve (elementary, middle, high)
    :param includeNeighbors: bool. False keeps only the address's own district (zones touching its zone still count)
    :return: dict with district number, neighbour district numbers, union shape and per-level zone indices; None outside NYC
    """
    layers, point = loadLayers(), shapely.geometry.Point(lon, lat)
    districts = layers["district"]
    mine = geometry.containing(districts["shapes"], lat, lon)
    if mine is None:
        return None
    mine = districts["numbers"][mine]
    myShape = shapely.union_all(byDistrict(districts["shapes"], {mine}))  # a district may consist of several polygons
    neighbors = {districts["numbers"][i] for i in geometry.neighbors(districts["shapes"], myShape, tolerance)} - {mine}
    neighbors = neighbors if includeNeighbors else set()
    answer = {"district": mine, "neighbors": neighbors, "zones": {},
              "union": shapely.union_all(byDistrict(districts["shapes"], neighbors | {mine}))}
    for level in levels:
        zones = layers[level]
        pairs = enumerate(zip(zones["features"], zones["shapes"]))
        myZone = next((i for i, (f, s) in pairs if hasSchool(f) and s.covers(point)), None)
        if myZone is None:
            continue  # no zone of this level at the address (e.g. districts with middle-school choice)
        touching = geometry.neighbors(zones["shapes"], zones["shapes"][myZone], tolerance)
        answer["zones"][level] = {"mine": myZone,
                                  "neighbors": {i for i in range(len(zones["features"]))  # incl. school-less areas, labelled
                                                if i != myZone  # touching zones, plus every zone of the shown districts
                                                and (i in touching or zones["districts"][i] in neighbors | {mine})},
                                  }
    return answer


def gradeLabel(code):
    """Human-readable grade code: 0K -> K, 05 -> 5, others unchanged."""
    return "K" if code == "0K" else code.lstrip("0") if code.isdigit() else code


def partialBands(grades, bands):
    """Return the selected multi-grade bands the school covers only in part (drives the ⚠️ marker)."""
    return [b for b in bands if len(GRADE_BANDS[b]) > 1 and set(GRADE_BANDS[b]) & grades and not set(GRADE_BANDS[b]) <= grades]


def parallel(function, items, progress=lambda _done: None):
    """
    Map function over items with a small thread pool (I/O-bound cache misses), preserving order.
    :param function: function. applied to each item
    :param items: list. the inputs
    :param progress: function. called on this (the script's) thread with the number of items done after each one
    :return: list. function's result for each item
    """
    answer = []
    with concurrent.futures.ThreadPoolExecutor(WORKERS) as pool:
        for result in pool.map(function, items):
            answer.append(result)
            progress(len(answer))
    return answer


def waitFor(function, text, container=st, status=lambda: ""):
    """
    Run function on a worker thread, showing the seconds waited after text in container, so a slow download looks alive.
    :param function: function. run with no arguments; it must not call Streamlit elements (it has no script context)
    :param text: str. what is being waited for
    :param container: st container. where the wait is shown
    :param status: function. returns more text to show after the seconds, read each second (e.g. the worker's progress)
    :return: function's result
    """
    slot, start = container.empty(), time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(1) as pool:
        future = pool.submit(function)
        while not concurrent.futures.wait([future], timeout=1).done:
            slot.info(f"{text}… {time.monotonic() - start:.0f} s{status()}")
    slot.empty()
    return future.result()


def locateSchool(school):
    """Return (lat, lon) from NYC GeoSearch, falling back to the directory's own (Web Mercator) point if GeoSearch fails."""
    found = geocode.geocode(geocode.schoolAddress(school))
    return (found["lat"], found["lon"]) if found is not None else schoolSearch.mercatorToLatLon(school["x"], school["y"])


def candidates(area, types, bands):
    """
    Schools of the selected types serving any selected grade, located inside the address's district or a neighbour.
    :param area: dict or None. from findArea (its union shape bounds the search); None keeps every such school in the city,
                 unlocated (no geocoding: enough for a citywide ranking)
    :param types: set (or tuple) of str. selected school type codes (see SCHOOL_TYPES)
    :param bands: list (or tuple) of str. selected grade bands (keys of GRADE_BANDS)
    :return: list of dict. directory records with gradeSet added, and lat, lon and partial (bands only partly served) when
             located in an area
    """
    codes = {c for b in bands for c in GRADE_BANDS[b]}
    answer = [{**s, "gradeSet": set(s["grades"].split(","))} for s in loadDirectory() if s["type"] in types]
    answer = [s for s in answer if s["gradeSet"] & codes]
    if area is None:
        return answer
    box = shapely.geometry.box(*area["union"].bounds).buffer(0.01)  # cheap pre-filter on directory points before geocoding
    answer = [s for s in answer if box.covers(shapely.geometry.Point(*reversed(schoolSearch.mercatorToLatLon(s["x"], s["y"]))))]
    for s, (lat, lon) in zip(answer, parallel(locateSchool, answer)):
        s["lat"], s["lon"], s["partial"] = lat, lon, partialBands(s["gradeSet"], bands)
    return [s for s in answer if area["union"].covers(shapely.geometry.Point(s["lon"], s["lat"]))]


def schoolPoint(school):
    """A school's (lat, lon): where it was located in the area, else its directory point (citywide pools aren't geocoded)."""
    return (school["lat"], school["lon"]) if "lat" in school else schoolSearch.mercatorToLatLon(school["x"], school["y"])


def nearCount(index, radius):
    """A sort measure: how many points of the index (from pointIndex) lie within radius metres of a school."""
    return lambda school: len(geometry.near(index["points"], index["tree"], *schoolPoint(school), radius))


def sortMeasure(key, bands, months, counties, today):
    """
    How to measure one sort metric at a school, loading its data (even when its map layer is off).
    :param key: str. a key of SORT_METRICS other than ranking.SCHOOL
    :param bands: list of str. selected grade bands
    :param months: int. months of crash history
    :param counties: list of str. boroughs whose speed cameras count
    :param today: datetime.date. the day the data is for
    :return: function(school) -> number or None (None: missing); or a key of SORT_STATUS when the data isn't there. A
             download that fails raises requests.RequestException
    """
    if key == "police":
        return nearCount(loadPoliceIndex(), crime.RADIUS)
    if key == "crashes":
        return nearCount(loadCrashIndex(today, months), crime.RADIUS)
    if key in SORT_CRIMES:
        data = loadCrime(today)
        return lambda school: crime.nearby(data["locations"], data["tree"], *schoolPoint(school))[SORT_CRIMES.index(key)]
    if key == "transit":
        stops = loadStopIndex()
        return lambda school: len({name for i in geometry.near(stops["points"], stops["tree"], *schoolPoint(school), transit.WALK)
                                   for name in stops["points"][i][2]})  # lines, not stops: each line counts once
    if key in ("teachers", "enrollment"):
        counts = loadConstituents(today)
        if counts is None:
            return "failed"
        return ((lambda school: teacherCount(school, counts)) if key == "teachers"
                else lambda school: enrollment(school, bands, counts))
    if key == "classSize":
        sizes = loadClassSize(today)
        return ("failed" if sizes is None
                else lambda school: classSize.generalAverage(sizes["schools"].get(school["locationCode"], []),
                                                             classSizeCodes(school, bands)))
    if key == "yellowBus":
        bus = loadSchoolBus()
        return (lambda school: yellowBusRoutes(school, bus)) if "year" in bus else "failed"
    if speedCameras.geoclientKey() == "":  # speed cameras can't be located without one
        return "failed"
    data = loadSpeedCameraData(today)
    built = [db.get(cameraKey(data, county)) for county in counties]
    return "loading" if None in built else nearCount(pointIndex([[c["lat"], c["lon"]] for b in built for c in b]), crime.RADIUS)


def sortMeasures(keys, bands, months, counties):
    """
    How to measure each checked sort metric whose data is there (see sortMeasure), and why the others are left out.
    :param keys: list of str. checked sort metrics, ranking.SCHOOL left out
    :param bands: list of str. selected grade bands
    :param months: int. months of crash history
    :param counties: list of str. boroughs whose speed cameras count
    :return: tuple (measures: dict of key -> function(school) -> number or None, status: dict of key -> SORT_STATUS key)
    """
    measures, status = {}, {}
    for key in keys:
        try:
            found = sortMeasure(key, bands, months, counties, datetime.date.today())
        except requests.RequestException as e:  # the other metrics still rank
            logging.warning(f"Sort metric {key} not loaded: {e = }")
            found = "failed"
        (status if isinstance(found, str) else measures)[key] = found
    return measures, status


@st.cache_resource(ttl="1d", show_spinner="Measuring every school in the city for the sort order…")
def loadCityValues(types, bands, months, keys, _measures):
    """
    The sort metrics' values of every school in the city of the types and grade bands; kept for the day.
    :param types: tuple of str. selected school type codes, sorted
    :param bands: tuple of str. selected grade bands
    :param months: int or None. months of crash history (None unless crashes are measured: only part of the cache key)
    :param keys: tuple of str. the sort metrics to measure
    :param _measures: dict. from sortMeasures (left out of the cache key)
    :return: dict of location code -> dict of metric key -> number or None
    """
    return {s["locationCode"]: {k: _measures[k](s) for k in keys} for s in candidates(None, types, bands)}


def rankSchools(schools, year, values, bucket=0, byHeading=False, order=ranking.DEFAULT_ORDER,
                progress=lambda _done, _total: None):
    """
    Fetch every candidate's Snapshot reports and rank each tab (ES, MS, HS, HST, EC, D75) separately.
    :param schools: list of dict. candidate directory records (from candidates): the pool ranked together
    :param year: int. Snapshot year
    :param values: dict of location code -> dict of sort metric key -> number or None. every school's sort metrics
    :param bucket: float. bucket width on the 0-1 scale (see ranking.rankVectors); 0 ranks on exact values
    :param byHeading: bool. True ranks on each heading's average instead of every metric separately
    :param order: tuple of (str, bool, int). the sort order (see ranking.rankTab)
    :param progress: function. called with the reports fetched so far and their total, after each one
    :return: tuple (tabs: dict of tab code -> list of tiers (see ranking.rankTab),
             unranked: list of school dicts with "reasons" (list of str) added)
    """
    index, definitions, upcoming = loadSnapshotMeta(year)
    reports = [(s, row) for s in schools for row in index.get(s["locationCode"], [])]
    datas = parallel(lambda pair: snapshot.fetch(year, pair[1]["dbn"], pair[1]["report_type"], skipErrors=True),
                     reports,
                     lambda done: progress(done, len(reports)),
                     )
    entries = {}
    reasons = {s["locationCode"]: [noSnapshotReason(s, year, upcoming)] for s in schools if s["locationCode"] not in index}
    for (s, row), data in zip(reports, datas):
        if not data:
            reasons.setdefault(s["locationCode"], []).append(f"Its {year} Snapshot is listed but the report couldn't be loaded.")
            continue
        if row["school_type"] not in snapshot.TABS:
            reasons.setdefault(s["locationCode"], []).append(f"This school type ({row['school_type']}) "
                                                             "isn't covered by any ranking.")
            continue
        for tab in snapshot.TABS[row["school_type"]]:
            entries.setdefault(tab, []).append({"school": s, "row": row, "data": data, "tab": tab,
                                                "extra": values[s["locationCode"]]})
    tabs = {}
    for tab in snapshot.TAB_NAMES:
        tiers, rest = ranking.rankTab(entries.get(tab, []), definitions[tab], bucket=bucket, byHeading=byHeading, order=order)
        for e in rest:
            reasons.setdefault(e["school"]["locationCode"], []).append(noComparisonReason(e))
        tabs.update({tab: tiers} if tiers else {})
    ranked = {e["school"]["locationCode"] for tiers in tabs.values() for tier in tiers for e in tier}
    return tabs, [{**s, "reasons": list(dict.fromkeys(reasons[s["locationCode"]]))}  # dict.fromkeys: drop repeats, keep order
                  for s in schools
                  if s["locationCode"] in reasons and s["locationCode"] not in ranked]  # a K-8 may rank in one tab only


@st.cache_resource(ttl="1d", show_spinner=False)  # run by waitFor, on a thread without a script context: no Streamlit elements
def loadCityRanking(year, types, bands, bucket, byHeading, order, months, _values, _progress=lambda _done, _total: None):
    """
    Every school in the city of the types and grade bands, ranked together as by rankSchools; kept for the day, so a
    search only cuts it down to its area (see ranking.areaTiers). Not to be changed: it is shared by every session. Must
    not call Streamlit elements, whose cached replay would fail; progress goes out through _progress as plain data.
    :param year: int. Snapshot year
    :param types: tuple of str. selected school type codes, sorted (hashable, for the cache)
    :param bands: tuple of str. selected grade bands
    :param bucket: float. see rankSchools
    :param byHeading: bool. see rankSchools
    :param order: tuple. see rankSchools
    :param months: int or None. see loadCityValues (only part of the cache key)
    :param _values: dict. see rankSchools, from loadCityValues (left out of the cache key)
    :param _progress: function. see rankSchools (left out of the cache key)
    :return: tuple, as from rankSchools
    """
    return rankSchools(candidates(None, types, bands), year, _values, bucket, byHeading, order, _progress)


def noSnapshotReason(school, year, upcoming):
    """
    Why a school has no Snapshot report at all: its type is never covered, it is new with its first report still
    embargoed, or (when the data can't tell) it may have opened after the latest report.
    :param school: dict. directory record
    :param year: int. the Snapshot year being ranked
    :param upcoming: set of str. location codes in next year's Snapshot index
    :return: str. one sentence for the Unranked tab
    """
    if school["type"] in NO_SNAPSHOT_TYPES:
        return "Pre-K centres and NYCEEC sites aren't covered by School Quality Snapshots."
    if school["locationCode"] in upcoming:
        return f"New school: its first Snapshot ({year + 1}) hasn't been released yet."
    return f"No School Quality Snapshot published for {year}. The school may have opened after that report."


def noComparisonReason(entry):
    """Why a school with a Snapshot report can't be ranked in the entry's tab: no metric has both a value and a city average."""
    tab, published = snapshot.TAB_NAMES[entry["tab"]], sum(v is not None for v in entry["values"].values())
    return (f"{tab}: every metric is suppressed or missing, so it can't be compared with the city average." if not published
            else f"{tab}: {published} of {len(entry['values'])} metrics published, "
                 "but none of them has a city average to compare against.")


def shortLabel(key, label):
    """Compact metric name for the map tooltip: a curated name for headline metrics, else the label cut at a word."""
    if key in SHORT_LABELS:
        return SHORT_LABELS[key]
    return label if len(label) <= SHORT_LENGTH else f"{label[:SHORT_LENGTH].rsplit(' ', 1)[0]}…"


def formatValue(key, value):
    """Display a metric: ratings and scores as numbers, shares as percentages."""
    if value is None:
        return "N/A"
    return f"{value:g}" if ranking.isScore(key, value) else f"{value:.0%}"


def formatDelta(key, value, city):
    """Signed difference from the city average, coloured: 🟢 better, 🔴 worse; '—' without a city value."""
    if value is None or city is None:
        return "—"
    delta = value - city
    text = f"{delta:+.2g}" if ranking.isScore(key, max(value, city)) else f"{delta * 100:+.0f} pts"
    return f"{'🟢' if delta > 0 else '🔴' if delta < 0 else '⚪'} {text}"


def schoolHeader(school, link=None, year=None):
    """HTML title line: name, ⚠️ for partly served bands (hover lists the grades served), 🔗 to the year's Snapshot page."""
    answer = f"<b>{html.escape(school['name'])}</b>"
    if school["partial"]:
        served = ", ".join(gradeLabel(g) for g in school["grades"].split(","))
        answer += f" <span title='Serves: {served}'>⚠️</span>"
    return answer if link is None else f"{answer} <a href='{link}' target='_blank' title='Open Snapshot ({year})'>🔗</a>"


def schoolDetails(school):
    """One-line summary: type, grade span and address."""
    grades = ", ".join(gradeLabel(g) for g in school["grades"].split(","))
    street = school["primaryAddressLine"].title()
    return f"{school['type']} · Grades {grades} · {street}, {school['boroughName']} {school['zip']}"


def compareKey(tab, dbn):
    """Session key of a school's Compare checkbox in a tab (per tab, since tabs rank on different metrics)."""
    return f"compare-{tab}-{dbn}"


def nearLine(extra, months):
    """
    Caption line of a school's ranked counts nearby: transit lines, then the counts within crime.RADIUS.
    :param extra: dict. sort metric key -> value, of the metrics ranked (an entry's "extra")
    :param months: int. months of crash history counted
    :return: str. "" when none of them is ranked
    """
    near = [f"{extra[k]:,} {label}{f' ({months} months)' if k == 'crashes' else ''}" for k, label in NEAR_LABELS.items()
            if k in extra]
    return " · ".join(([f"🚇 {extra['transit']:,} transit lines within {transit.WALK:,} m"] if "transit" in extra else [])
                      + ([f"📍 {' · '.join(near)} within {crime.RADIUS} m"] if near else []))


def renderCard(entry, year, months):
    """
    Render one ranked school: Compare checkbox, header, details, badges, its ranked counts nearby and a scrollable metric
    table.
    :param entry: dict. a ranked entry (see rankSchools)
    :param year: int. Snapshot year
    :param months: int. months of crash history the ranking counted
    """
    school, row = entry["school"], entry["row"]
    with st.container(border=True):
        link = snapshot.pageUrl(year, row["dbn"], row["report_type"])
        badges = " · <code>imputed</code>" if entry["imputed"] else ""
        tick, title = st.columns([1, 30], vertical_alignment="center")
        tick.checkbox("Compare",
                      key = compareKey(entry["tab"], row["dbn"]),
                      label_visibility = "collapsed",
                      persist_state = "session",  # kept while hidden, and read by the Compare page
                      )
        dbn = f"<span style='color:gray'>{row['dbn']}</span>"
        title.markdown(f"{schoolHeader(school, link, year)} {dbn}{badges}", unsafe_allow_html=True)
        st.caption(f"{schoolDetails(school)} · **{entry['badge']:.0%} of metrics above city average**")
        schoolCaptions(school)
        near = nearLine(entry["extra"], months)
        if near:
            st.caption(near)
        table = [{"Metric": m["label"],
                  "Raw": (f"{formatValue(m['key'], entry['filled'][m['key']])} (imputed)" if m["key"] in entry["imputed"]
                          else formatValue(m["key"], entry["values"][m["key"]])),
                  "Δ vs city": formatDelta(m["key"], entry["values"][m["key"]], m["city"]),
                  } for m in entry["metrics"]]
        st.dataframe(table, height=300, hide_index=True)


def compareChart(rows, names, percent):
    """
    Vega-Lite grouped horizontal bar chart: one group per metric, one bar per school, ⚠️ after imputed bars.
    :param rows: list of dict. one per (school, metric) with school, metric, value, shown and imputed
    :param names: list of str. school names, in colour order
    :param percent: bool. True for the 0-100% metrics chart, False for ratings and scores
    :return: dict. the chart spec
    """
    axis = {"format": ".0%"} if percent else {"format": "d", "tickMinStep": 1}  # ratings/scores are integers: whole ticks only
    labelAxis = {"labelLimit": 360,  # long metric names are cut with "…"; hovering a label shows it in full
                 "encode": {"labels": {"interactive": True, "update": {"tooltip": {"signal": "datum.value"}}}}}
    color = {"field": "school", "title": None, "scale": {"domain": names, "range": COMPARE_COLORS},
             "legend": {"orient": "top", "columns": 2, "labelLimit": 400}}
    return {"data": {"values": rows},
            "height": {"step": 14 * len(names) + 6},  # one band per metric holding a bar per school
            "encoding": {"y": {"field": "metric", "type": "nominal", "sort": None, "title": None, "axis": labelAxis},
                         "yOffset": {"field": "school", "sort": names},
                         "x": {"field": "value", "type": "quantitative", "title": None, "axis": axis,
                               "scale": {"domain": [0, 1]} if percent else {"zero": True}},
                         "tooltip": [{"field": "school"}, {"field": "metric"}, {"field": "shown", "title": "value"},
                                     {"field": "imputed"}],
                         },
            "layer": [{"mark": {"type": "bar", "cornerRadiusEnd": 4, "height": {"band": 0.85}},
                       "encoding": {"color": color}},
                      {"transform": [{"filter": "datum.imputed"}],
                       "mark": {"type": "text", "text": "⚠️", "align": "left", "dx": 3, "fontSize": 11}},
                      ],
            }


def compareCharts(entries):
    """
    Chart schools of one tab side by side across every metric any of them has, percentages and scores separately.
    :param entries: list of dict. each has school (name), row (dbn), metrics, values, and filled/imputed (may be empty)
    """
    names = [f"{e['school']['name']} ({e['row']['dbn']})" for e in entries]
    rows = [{"school": n, "metric": m["label"], "key": m["key"], "imputed": m["key"] in e["imputed"],
             "value": e["filled"].get(m["key"], e["values"][m["key"]])}
            for n, e in zip(names, entries) for m in e["metrics"]]
    rows = [{**r, "shown": formatValue(r["key"], r["value"])} for r in rows if r["value"] is not None]
    scored = {r["key"] for r in rows if ranking.isScore(r["key"], r["value"])}  # a metric with any score-like value is a score
    for title, percent in (("Percentages", True), ("Ratings (1–4) and scores", False)):
        part = [r for r in rows if (r["key"] in scored) != percent]
        if part:
            st.subheader(title)
            st.vega_lite_chart(spec=compareChart(part, names, percent), width="stretch")


@st.dialog("Compare schools", width="large")
def compareDialog(entries):
    """Modal comparing the checked schools of one tab across every metric any of them has (imputed values flagged)."""
    st.caption("⚠️ marks a value imputed with the tab's median (the school's own value was suppressed or missing).")
    compareCharts(entries)


def tierSearch(signature, pool=None, tiers=None, definitions=None, bucket=0, byHeading=False, target=0,
               order=ranking.DEFAULT_ORDER):
    """
    Start, keep or stop the background search for settings that shrink the open tab's Tier 1 (see ranking.smallerTier).
    A search runs in a child process per signature (ranking.py run as a script, so the app isn't re-imported there); a new
    signature kills the old one. Nothing starts when the Tier 1 is small enough or its signature was declined.
    :param signature: tuple or None. what the search depends on (tab, address, filters, settings); None stops any search
    :param pool: list of tiers. the open tab's whole ranked pool (citywide or the area's), before cutting to the area
    :param tiers: list of tiers. the open tab's area tiers (from ranking.areaTiers)
    :param definitions: list of dict. the open tab's metric definitions
    :param bucket: int. current bucket width in percentage points
    :param byHeading: bool. current heading averaging
    :param target: int. largest acceptable Tier 1
    :param order: tuple. the sort order, kept by the search (see ranking.rankTab)
    :return: None. the search is kept in st.session_state.tierSearch
    """
    running = st.session_state.get("tierSearch")
    if running is not None and running["signature"] == signature:
        return  # already searching (or searched) for this
    if running is not None:
        running["process"].terminate()  # stale: its inputs changed (no-op if finished)
        running["process"].wait()  # reap it
        running["process"].stdout.close()
        del st.session_state.tierSearch
    if signature is None or signature in st.session_state.get("declinedTiers", set()) or len(tiers[0]) <= target:
        return
    entries = [{"school": {"locationCode": e["school"]["locationCode"]}, "data": e["data"], "extra": e["extra"]}
               for tier in pool for e in tier]
    codes = {e["school"]["locationCode"] for tier in tiers for e in tier}
    process = subprocess.Popen([sys.executable, ranking.__file__], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    process.stdin.write(pickle.dumps((entries, definitions, codes, bucket, byHeading, target, order)))
    process.stdin.close()
    st.session_state.tierSearch = {"signature": signature, "process": process, "done": False,
                                   "tier": f"Tier {tiers[0][0]['tier']}", "size": len(tiers[0]), "bucket": bucket,
                                   "byHeading": byHeading}


@st.fragment(run_every=TIER_POLL)
def pollTierSearch():
    """While a Tier 1 search runs, check it; when it finds settings, rerun the page to suggest them (else stay quiet)."""
    search = st.session_state.tierSearch
    if search["done"] or search["process"].poll() is None:
        return  # already read (the fragment ticks on until the next full run when nothing was found), or still searching
    search["done"] = True
    with search["process"].stdout as infile:
        found = pickle.loads(infile.read()) if search["process"].returncode == 0 else None  # else it crashed
    if found is None:
        return
    st.session_state.tierSuggestion = found
    st.rerun(scope="app")


def tierChanges(bucket, byHeading, search):
    """The settings that change from the search's to (bucket, byHeading), as text, e.g. ["Bucket size 0 → 7"]."""
    return ([f"Bucket size {search['bucket']} → {bucket}"] if bucket != search["bucket"] else []) + \
        ([f"averaging within headings {ON_OFF[search['byHeading']]} → {ON_OFF[byHeading]}"]
         if byHeading != search["byHeading"] else [])


def applyTier(bucket, byHeading):
    """
    Apply button's callback: set the ranking settings before their widgets are drawn, and leave a confirmation for the
    page's next full run to toast (a callback of a dialog, which reruns as a fragment, mustn't draw anything itself).
    """
    st.session_state.bucket, st.session_state.byHeading = bucket, byHeading
    st.session_state.tierToast = f"Ranking settings updated: Bucket size {bucket}, averaging within headings {ON_OFF[byHeading]}"


def declineTier():
    """No thanks button's (and the dialog's dismissal) callback: don't suggest for this signature again this session."""
    st.session_state.declinedTiers = st.session_state.get("declinedTiers", set()) | {st.session_state.tierSearch["signature"]}


@st.dialog("Fewer Tier 1 schools", on_dismiss=declineTier)
def tierDialog(tab, suggestion):
    """
    Modal suggesting the settings found by the Tier 1 search.
    :param tab: str. the open tab's name
    :param suggestion: tuple (bucket, byHeading, size). from ranking.smallerTier
    """
    search = st.session_state.tierSearch
    bucket, byHeading, size = suggestion
    st.write(f"{search['tier']} of {tab} has {search['size']} schools. That's a lot of top-tier schools. Adjusting"
             f" {', '.join(tierChanges(bucket, byHeading, search))}, would reduce the number of top-tier schools to {size},"
             " bubbling up the best of the best.")
    apply, decline = st.columns(2)
    if (apply.button("Apply", type="primary", on_click=applyTier, args=(bucket, byHeading), width="stretch")
            or decline.button("No thanks", on_click=declineTier, width="stretch")):
        st.rerun()  # the whole page, not just the dialog: closes it and re-ranks


def comparePage():
    """
    Compare page: one tab per Snapshot tab, each with a picker over every school that has that report (preselected with
    the schools ticked on the search page) and the same charts as the Compare dialog, on the schools' own values only.
    """
    year = snapshot.latestYear()
    index, definitions, _upcoming = loadSnapshotMeta(year)
    reports = {}  # tab -> dbn -> Snapshot index row
    for row in (row for rows in index.values() for row in rows):
        for tab in snapshot.TABS.get(row["school_type"], []):
            reports.setdefault(tab, {})[row["dbn"]] = row
    ticked = {tab: [dbn for dbn in reports[tab] if st.session_state.get(compareKey(tab, dbn))] for tab in reports}
    tabCodes = [t for t in snapshot.TAB_NAMES if t in reports]
    labels = [snapshot.TAB_NAMES[t] for t in tabCodes]
    selectedTab = next((label for label, t in zip(labels, tabCodes) if ticked[t]), labels[0])  # first tab with ticks
    for tab, container in zip(tabCodes, st.tabs(labels, default=selectedTab)):
        with container:
            picked = st.multiselect("Schools to compare",
                                    sorted(reports[tab], key=lambda dbn: reports[tab][dbn]["school"]),
                                    default = ticked[tab],
                                    format_func = lambda dbn: f"{reports[tab][dbn]['school']} ({dbn})",
                                    max_selections = len(COMPARE_COLORS),
                                    placeholder = "Add schools…",
                                    key = f"comparePick-{tab}",
                                    )
            rows = [reports[tab][dbn] for dbn in picked]
            datas = parallel(lambda row: snapshot.fetch(year, row["dbn"], row["report_type"], skipErrors=True), rows)
            compareCharts([{"school": {"name": row["school"]}, "row": row, "metrics": definitions[tab], "filled": {},
                            "imputed": set(), "values": {m["key"]: snapshot.parseValue(data.get(m["key"], ""))
                                                         for m in definitions[tab]}}
                           for row, data in zip(rows, datas)])


def findSchoolBox(tab, schools):
    """Type-ahead picker over the schools in a tab; returns the chosen location code, or None to show everyone."""
    names = {s["locationCode"]: s["name"] for s in schools}
    return st.selectbox("Find a school in this tab",
                        sorted(names, key=names.get),
                        index = None,
                        format_func = names.get,
                        placeholder = "Find a school in this tab…",
                        key = f"find-{tab}",
                        label_visibility = "collapsed",
                        )


def tooltipFields(school, entries, headline, pool=""):
    """
    Plain-text hover fields for a school's map point. Streamlit HTML-escapes values substituted into the tooltip
    template, so all markup lives in TOOLTIP_HTML and these fields carry text only, lines separated by newlines.
    :param school: dict. directory record (with partial bands)
    :param entries: list of dict. the school's ranked entries, one per tab
    :param headline: set of str. metric keys to list under each tab
    :param pool: str. after each tier number: " citywide" for citywide tiers, "" for the area's
    :return: dict with name (title line) and body (newline-separated details, tiers and headline metrics)
    """
    lines = [schoolDetails(school)]
    if school["partial"]:
        lines.append(f"⚠️ Serves: {', '.join(gradeLabel(g) for g in school['grades'].split(','))}")
    lines += school["bus"] + school["constituents"] + school["classSize"]
    for e in entries:
        lines.append(f"▸ {snapshot.TAB_NAMES[e['tab']]} tier {e['tier']}{pool} · {e['row']['dbn']} · {e['badge']:.0%} above city")
        lines += [f"{shortLabel(m['key'], m['label'])}: {formatValue(m['key'], e['values'][m['key']])}"
                  for m in e["metrics"] if m["key"] in headline]
    lines += [] if entries else ["Unranked (no Snapshot data)"]
    return {"name": f"{school['name']}{' ⚠️' if school['partial'] else ''}", "body": "\n".join(lines)}


def bestTier(school, entriesBySchool):
    """The rank (see ranking.areaTiers) of the school's best tier across its tabs, or None if it is unranked."""
    return min((e["rank"] for e in entriesBySchool.get(school["locationCode"], [])), default=None)


def tierLegend(tiers, pool=""):
    """
    Colour key of the map's school dots: TIER_LEGEND for the area's own tiers, else the tab's citywide tier numbers in
    their colours (by rank in the area; the last colour also covers the deeper tiers).
    :param tiers: list of tiers. the selected tab's, from ranking.areaTiers
    :param pool: str. " citywide" for citywide tiers, "" for the area's
    :return: str. the key's HTML
    """
    if not pool:
        return TIER_LEGEND
    keys = [legendKey(TIER_COLORS[k], f"Tier {t[0]['tier']}{'+' if k == TIER_COUNT - 1 and len(tiers) > TIER_COUNT else ''}")
            for k, t in enumerate(tiers[:TIER_COUNT])]
    return " ".join(keys + [legendKey(UNRANKED_COLOR, "Unranked"), f"(tiers ranked{pool})"])


def mapPoint(schools, entriesBySchool, headline, kind, pool=""):
    """
    One map point for the schools at one location: coloured by the best tier among them, selecting that school when
    clicked, and with a tooltip listing every school there, best first, separated by rules.
    :param schools: list of dict. directory records sharing lat and lon
    :param entriesBySchool: dict. location code -> the school's ranked entries (in the selected tab only)
    :param headline: set of str. metric keys to list in the tooltip
    :param kind: str. what the schools are, plural (e.g. "elementary schools"), for the tooltip title of a shared point
    :param pool: str. see tooltipFields
    :return: dict. the point's code, lat, lon, color, name and body
    """
    tiers = {s["locationCode"]: bestTier(s, entriesBySchool) for s in schools}  # ranks: colour indices
    schools = sorted(schools, key=lambda s: tiers[s["locationCode"]] if tiers[s["locationCode"]] is not None else math.inf)
    tier = tiers[schools[0]["locationCode"]]
    fields = [tooltipFields(s, entriesBySchool.get(s["locationCode"], []), headline, pool) for s in schools]
    answer = {"code": schools[0]["locationCode"], "lat": schools[0]["lat"], "lon": schools[0]["lon"], **fields[0],
              "color": TIER_COLORS[min(tier, len(TIER_COLORS)) - 1] if tier is not None else UNRANKED_COLOR}
    if len(fields) == 1:
        return answer
    return answer | {"name": f"{len(fields)} {kind} at this address",
                     "body": f"\n{TOOLTIP_RULE}\n".join(f"{f['name']}\n{f['body']}" for f in fields)}


def mapFeature(feature, district, level=None):
    """
    Copy of a polygon feature carrying the map tooltip's name/body fields and its district's border colour
    (the cached feature is left untouched).
    :param feature: dict. GeoJSON feature of a district or a zone
    :param district: int or None. number of the district the polygon is (or lies in)
    :param level: str or None. zone level (elementary/middle/high); None for a district polygon
    :return: dict. the feature with name, body and lineColor added to its properties
    """
    color = loadLayers()["district"]["colors"].get(district, UNRANKED_COLOR)  # grey for a zone outside every district
    properties = {**feature["properties"], "lineColor": color + [220]}
    if level is None:
        return {**feature, "properties": {**properties, "name": f"District {district}", "body": ""}}
    if not hasSchool(feature):  # parks and choice areas: say so, with the city's remark (e.g. "Prospect Park")
        remark = feature["properties"].get("REMARKS", feature["properties"].get("Remarks", "")).strip()
        body = f"{remark}\nDistrict {district}" if remark else f"District {district}"
        return {**feature, "properties": {**properties, "name": f"{level.title()} area with no zoned school", "body": body}}
    name = f"{level.title()} zone {feature['properties']['DBN'].strip()}"  # the zoned school's DBN identifies the zone
    return {**feature, "properties": {**properties, "name": name, "body": f"District {district}"}}


def polygonLayer(features, fillColor=None, dashed=False):
    """
    GeoJSON layer for a set of polygons, each outlined in its own lineColor (see mapFeature).
    :param features: list of dict. GeoJSON features from mapFeature
    :param fillColor: list of int or None. RGB to fill translucent with (own district/zone); None draws the outline only
    :param dashed: bool. dash the outline (zones), so zones read apart from the solid district borders of the same colour
    :return: pdk.Layer
    """
    return pdk.Layer("GeoJsonLayer",
                     {"type": "FeatureCollection", "features": features},
                     stroked = True,
                     filled = True,  # always filled, transparent for outlines, so hovering anywhere inside shows the tooltip
                     get_fill_color = fillColor + [60] if fillColor is not None else [0, 0, 0, 0],
                     get_line_color = "properties.lineColor",
                     line_width_min_pixels = 1 if fillColor is None else 3,
                     extensions = [{"@@type": "PathStyleExtension", "dash": True}] if dashed else [],
                     get_dash_array = [6, 4],  # pixels on, pixels off
                     dash_justified = True,
                     pickable = True,
                     )


def transitLayers(modes, area, location, schools):
    """
    Map layers for the shown transit modes: the routes crossing the area (express buses only when they link home and a
    school) and, around home and each school, the nearest stops of those routes.
    :param modes: list of str. transit modes to show (keys of TRANSIT_LABELS); none gives no layers
    :param area: shapely geometry. the searched district, plus its neighbours when they are shown
    :param location: dict. the searched address (lat, lon)
    :param schools: list of dict. directory records of the schools on the map (lat, lon)
    :return: list of pdk.Layer
    """
    if not modes:
        return []
    networks = [loadTransit(m) for m in modes]
    stops = {i: s for n in networks for i, s in n["stops"].items()}
    homeAndSchools = [(location["lat"], location["lon"])] + [(s["lat"], s["lon"]) for s in schools]
    routes = transit.shownRoutes({i: r for n in networks for i, r in n["routes"].items()}, stops, area, homeAndSchools[0],
                                 homeAndSchools[1:])
    paths = [{"path": p, "color": r["color"], "width": ROUTE_WIDTH[r["mode"]]}
             for r in sorted(routes.values(), key=lambda r: r["mode"] == "bus") for p in r["paths"]]  # buses over subway
    markers = [{**stops[i], "icon": STOP_ICONS[stops[i]["mode"]], "size": STOP_SIZE[stops[i]["mode"]],
                "body": "\n".join([f"{'Subway station' if stops[i]['mode'] == 'subway' else 'Bus stop'}:"]  # one line per route
                                  + [f"{routes[r]['name']} · {routes[r]['longName']}" for r in served])}
               for i, served in transit.nearestStops(routes, stops, homeAndSchools).items()]
    return [pdk.Layer("PathLayer",
                      paths,
                      id = "routes",
                      get_path = "path",
                      get_color = "color",
                      get_width = "width",
                      width_units = "'pixels'",  # quoted: pydeck turns bare strings into data accessors
                      cap_rounded = True,
                      joint_rounded = True,  # not pickable: the stops' tooltips name the routes
                      ),
            pdk.Layer("IconLayer",  # subway stations as triangles, bus stops as squares
                      markers,
                      id = "stops",
                      get_position = ["lon", "lat"],
                      get_icon = "icon",
                      get_size = "size",
                      pickable = True,
                      ),
            ]


def policeLayers(show, area, location):
    """
    Map layer of the NYPD station houses of the precincts overlapping the area, and the one nearest the address, as shields
    naming the precinct, address and phone on hover.
    :param show: bool. draw the layer
    :param area: shapely geometry. the searched district, plus its neighbours when they are shown
    :param location: dict. the searched address (lat, lon)
    :return: list of pdk.Layer. none when hidden
    """
    if not show:
        return []
    precincts = police.nearby(loadPolice(), loadPrecinctShapes(), area, location["lat"], location["lon"])
    return [pdk.Layer("IconLayer",
                      [{**p, "icon": POLICE_ICON, "body": f"{p['address']}, {p['borough']}\n{p['phone']}"} for p in precincts],
                      id = "police",
                      get_position = ["lon", "lat"],
                      get_icon = "icon",
                      get_size = POLICE_SIZE,
                      pickable = True,
                      )]


def skullShape(color):
    """Markup of a skull and crossbones in an RGB colour, outlined in white, drawn in a 24×24 box for svgIcon."""
    fill = f"rgb({','.join(map(str, color))})"
    bones, skull = "M4 14 20 21M20 14 4 21", "<circle cx='12' cy='9' r='7'/><rect x='8' y='11' width='8' height='6.5' rx='1.5'/>"
    return (f"<path d='{bones}' stroke='white' stroke-width='5' stroke-linecap='round'/>"  # white outline, then the bones
            f"<path d='{bones}' stroke='{fill}' stroke-width='3' stroke-linecap='round'/>"
            f"<g fill='white' stroke='white' stroke-width='2.5' stroke-linejoin='round'>{skull}</g><g fill='{fill}'>{skull}</g>"
            "<g fill='white'><circle cx='9.3' cy='9' r='1.9'/><circle cx='14.7' cy='9' r='1.9'/>"  # eyes,
            "<path d='M12 11.6 10.9 13.6h2.2z'/></g>"  # nose
            "<path d='M10.5 15.2v2.3M12 15.2v2.3M13.5 15.2v2.3' stroke='white' stroke-width='0.8'/>")  # and teeth


def countColor(count, most):
    """RGB colour of a count (a place's crashes, a camera's tickets) on the orange -> red -> black ramp, log-scaled to most."""
    return rampColor(CRASH_RAMP, math.log(count) / math.log(most) if most > 1 else 0)


def countLegend(most, glyph, text):
    """Colour key under the map for icons coloured by countColor: glyphs for log-spaced counts from 1 to most, then text."""
    keyCounts = sorted({round(most ** (i / (KEY_STEPS - 1))) for i in range(KEY_STEPS)})
    return " ".join([f"<span style='color:rgb({','.join(map(str, countColor(n, most)))})'>{glyph}</span> {n:,}"
                     for n in keyCounts] + [text])


def crashLayers(months, area, citywide=True):
    """
    Map layer of the places in the area where vehicles hit pedestrians in the last months, as skull-and-crossbones icons
    coloured by the place's crash count against the pool's highest count (orange: one crash, black: the pool's worst place),
    with the colour key to show under the map.
    :param months: int or None. months of history to show; None hides the layer
    :param area: shapely geometry. the searched district, plus its neighbours when they are shown
    :param citywide: bool. True compares against every place in the city, False against the area's places only
    :return: (list of pdk.Layer, str). the layers and the colour key's HTML; none and "" when hidden or not loaded
    """
    if months is None:
        return [], ""
    today = datetime.date.today()
    try:
        places = crashes.places(loadCrashes(today), months, today, area)
        most = loadCrashMax(today, months) if citywide else crashes.most(places)
    except requests.RequestException as e:  # NYC Open Data is often briefly unavailable; the rest of the map still works
        st.warning(f"Couldn't load pedestrian crash data: {e}")
        return [], ""
    icons = {n: svgIcon(skullShape(countColor(n, most))) for n in {p["crashes"] for p in places}}  # one per distinct count
    points = [{**p, "name": p["place"] if p["place"] else "Pedestrian crashes", "icon": icons[p["crashes"]],
               "body": f"{p['crashes']} pedestrian crash{'es' if p['crashes'] > 1 else ''} in {months} months\n"
                       f"{p['injured']} injured · {p['killed']} killed\nLatest: {p['last']}"}
              for p in places]
    legend = countLegend(most, "☠", f"pedestrian crashes at a place in {months} months"
                                    f" ({'city' if citywide else 'area'}'s highest: {most})")
    return [pdk.Layer("IconLayer",
                      points,
                      id = "crashes",
                      get_position = ["lon", "lat"],
                      get_icon = "icon",
                      get_size = CRASH_SIZE,
                      pickable = True,
                      )], legend


def cameraShape(color):
    """Markup of a camera in an RGB colour, outlined in white, its lens facing up (north) in a 24×24 box for svgIcon."""
    return (f"<g fill='rgb({','.join(map(str, color))})' stroke='white' stroke-width='1.5' stroke-linejoin='round'>"
            "<path d='M9.5 10 7 3.5h10L14.5 10z'/><rect x='6' y='10' width='12' height='10' rx='2'/></g>"  # lens cone, body
            "<circle cx='12' cy='15' r='2.2' fill='white'/>")


def ordinal(n):
    """English ordinal of a positive integer: 1 -> "1st", 12 -> "12th", 23 -> "23rd"."""
    return f"{n}{'th' if 11 <= n % 100 <= 13 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


@st.cache_resource(ttl="1d", show_spinner="Finding this year's speed camera tickets on NYC Open Data…")
def loadSpeedCameraData(today):
    """The fiscal year's ticket dataset (id, fiscalYear, updated), looked up once a day."""
    return speedCameras.dataset(today)


def cameraKey(data, county):
    """Cache key of one borough's built speed cameras, for one monthly update of the ticket data."""
    return f"speedCameras:{county}:{speedCameras.version(data)}"


def buildCameras(data, county, status):
    """
    Build and cache one borough's speed cameras: count its tickets on NYC Open Data and locate every camera through
    Geoclient, showing the progress in status (in the sidebar, so the map stays on screen meanwhile).
    :param data: dict. the ticket dataset, from loadSpeedCameraData
    :param county: str. borough code (a key of speedCameras.BOROUGHS)
    :param status: st container. where the progress is shown
    """
    borough, periods = speedCameras.BOROUGHS[county], speedCameras.periods(data, datetime.date.today())
    places = speedCameras.locations([r for i, period in enumerate(periods, 1)  # a month at a time: a whole borough can time out
                                     for r in waitFor(lambda: speedCameras.tickets(data, county, period),  # run before the next
                                                      f"Counting {borough}'s FY{data['fiscalYear']} speed camera tickets on NYC"
                                                      f" Open Data: part {i} of {len(periods)}",
                                                      status,
                                                      )])
    bar = status.progress(0.0)
    located = [c for c in parallel(lambda place: speedCameras.locate(place, county), places,
                                   progress = lambda done: bar.progress(done / len(places),
                                                                        text = f"Locating {borough}'s speed cameras: {done:,}"
                                                                               f" of {len(places):,} places",
                                                                        ),
                                   )
               if c is not None]
    bar.empty()
    logging.info(f"Speed camera places located in {borough}: {len(located)} of {len(places)}")  # test_live checks the share
    db.put(cameraKey(data, county), speedCameras.merge(located))


def loadMissingCameras(counties, status):
    """
    Build the boroughs' speed cameras that speedCameraLayers found missing, then rerun to draw them; called once the rest of
    the page is drawn. A failed download is reported in status and retried on the next run.
    :param counties: list of str. borough codes to build; none does nothing
    :param status: st container. where the progress or the failure is shown
    """
    try:
        for county in counties:
            buildCameras(loadSpeedCameraData(datetime.date.today()), county, status)
    except requests.RequestException as e:  # NYC Open Data or Geoclient unavailable (or the key refused)
        status.warning(f"Couldn't load speed camera data: {e}")
    else:
        if counties:
            st.rerun()  # draw the built cameras


def areaCounties(area):
    """The boroughs (speedCameras.BOROUGHS codes) of the area's districts (area from findArea), sorted."""
    return sorted({DISTRICT_COUNTIES[d] for d in area["neighbors"] | {area["district"]}})


def speedCameraLayers(show, citywide, area):
    """
    Map layer of the speed cameras in the area, as camera icons facing their oncoming traffic, coloured by their tickets this
    fiscal year against the busiest camera of the pool (the area's boroughs, or the city), with the colour key to show under
    the map.
    :param show: bool. draw the layer
    :param citywide: bool. compare against every camera in the city rather than the area's boroughs
    :param area: dict. from findArea (district, neighbors, union)
    :return: (list of pdk.Layer, str, list of str). the layers, the colour key's HTML and the boroughs whose cameras aren't
             built yet (for loadMissingCameras; the layer waits for them); none, "" and none when hidden or not loaded
    """
    if not show:
        return [], "", []
    counties = list(speedCameras.BOROUGHS) if citywide else areaCounties(area)
    try:
        data = loadSpeedCameraData(datetime.date.today())
    except requests.RequestException as e:  # NYC Open Data unavailable; the rest still works
        st.warning(f"Couldn't load speed camera data: {e}")
        return [], "", []
    built = {county: db.get(cameraKey(data, county)) for county in counties}
    missing = [county for county, cameras in built.items() if cameras is None]
    if missing:
        return [], "📷 Loading speed cameras… (progress in the sidebar)", missing
    pool = [c for cameras in built.values() for c in cameras]
    poolName = "the city" if citywide else " and ".join(speedCameras.BOROUGHS[c] for c in counties)
    most = max((c["tickets"] for c in pool), default=1)
    inside = shapely.contains_xy(area["union"], [c["lon"] for c in pool], [c["lat"] for c in pool])
    shown = [c for c, isInside in zip(pool, inside) if isInside]
    icons = {n: svgIcon(cameraShape(countColor(n, most))) for n in {c["tickets"] for c in shown}}  # one per distinct count
    year = data["fiscalYear"]
    points = [{**c, "icon": icons[c["tickets"]],
               "body": "\n".join([f"{speedCameras.DIRECTION_NAMES[c['direction']]} traffic" if c["direction"] is not None
                                  else "Traffic direction not recorded",
                                  f"{c['tickets']:,} speeding tickets in FY{year} (since 1 Jul {year - 1})",
                                  f"{ordinal(1 + sum(p['tickets'] > c['tickets'] for p in pool))} busiest of {len(pool):,}"
                                  f" cameras in {poolName}"])}
              for c in shown]
    legend = countLegend(most, "■", f"speed camera tickets in FY{year} (busiest camera in {poolName}: {most:,});"
                                    " each camera faces the traffic it photographs")
    return [pdk.Layer("IconLayer",
                      points,
                      id = "speedCameras",
                      get_position = ["lon", "lat"],
                      get_icon = "icon",
                      get_size = CAMERA_SIZE,
                      get_angle = "angle",
                      pickable = True,
                      )], legend, []


@st.cache_data(ttl="1d", show_spinner=False)
def crimeDates(today):
    """The year-to-date crime data's report dates as text, e.g. "1 Jan – 30 Sep 2026"; "this year" if they can't be read."""
    try:
        first, last = (datetime.date.fromisoformat(d) for d in crime.reportDates(today))
    except requests.RequestException as e:  # only the wording suffers
        logging.warning(f"Crime report dates not loaded: {e = }")
        return "this year"
    return f"{first.day} {first:%b} – {last.day} {last:%b %Y}"


def crimeBars(counts, most):
    """
    Markup of a felony bar and a misdemeanor bar standing right of the centre of a 24×24 box (where the school's dot is),
    each as tall as its count against the pool's highest (most), which fills the box's top half; for svgIcon.
    """
    return "".join(f"<rect x='{x}' y='{12 - h:.2f}' width='3' height='{h:.2f}' fill='rgb({','.join(map(str, color))})'"
                   " stroke='white' stroke-width='0.4'/>"
                   for x, color, h in zip([13.5, 17], CRIME_COLORS, [12 * n / m for n, m in zip(counts, most)]))


def crimeLayers(show, points, dates, citywide=True):
    """
    Map layer of a felony bar (red) and a misdemeanor bar (orange) beside each school on the map, as tall as the crimes
    reported within crime.RADIUS in the data's dates against the most near any school in the pool (the city, or the schools
    on the map), with the key to show under the map.
    :param show: bool. draw the bars
    :param points: list of dict. the schools' map points (lat, lon, name), one per address
    :param dates: str. the data's report dates, from crimeDates
    :param citywide: bool. True compares against every school in the directory, False against the points only
    :return: (list of pdk.Layer, str). the layers and the key's HTML; none and "" when hidden or not loaded
    """
    if not show:
        return [], ""
    try:
        data = loadCrime(datetime.date.today())
    except requests.RequestException as e:  # NYC Open Data is often briefly unavailable; the rest of the map still works
        st.warning(f"Couldn't load NYPD crime data: {e}")
        return [], ""
    counts = [crime.nearby(data["locations"], data["tree"], p["lat"], p["lon"]) for p in points]
    most = data["most"] if citywide else crime.most(counts)
    bars = [{"lat": p["lat"], "lon": p["lon"], "name": p["name"], "icon": svgIcon(crimeBars(c, most)),
             "body": f"Reported within {crime.RADIUS} m:\n{c[0]} felonies · {c[1]} misdemeanors"}
            for p, c in zip(points, counts)]
    legend = (" ".join(f"<span style='color:rgb({','.join(map(str, c))})'>▮</span> {label}"
                       for c, label in zip(CRIME_COLORS, ["felonies", "misdemeanors"]))
              + f" reported within {crime.RADIUS} m of a school, {dates}; a full bar is the most near any school"
              f" {'in the city' if citywide else 'on the map'} ({most[0]} felonies, {most[1]} misdemeanors)")
    return [pdk.Layer("IconLayer",
                      bars,
                      id = "crimes",
                      get_position = ["lon", "lat"],
                      get_icon = "icon",
                      get_size = CRIME_BAR_SIZE,
                      pickable = True,
                      )], legend


def activeTabLabel(labels):
    """
    The label of the selected school tab, which decides the schools on the map. The tab labels carry counts that change
    with the filters, so the stored selection is matched by tab name and stored back with the current count.
    :param labels: list of str. this run's tab labels, e.g. "Elementary (12)"
    :return: str. the selected label; the first one when no tab was selected yet
    """
    stored = st.session_state.get(TABS_KEY)
    name = stored.rsplit(" (", 1)[0] if stored is not None else None
    answer = next((label for label in labels if label.rsplit(" (", 1)[0] == name), labels[0])
    st.session_state[TABS_KEY] = answer  # set before the tabs are drawn, so they open on it
    return answer


def useMyLocation():
    """
    Locate button's callback (runs before the rerun, so before the searchbox is drawn): store the reverse-geocoded
    position and drop the searchbox's state, so it is re-created empty and shows the found address as its text.
    """
    position = st.session_state.locateButton.position
    st.session_state.myLocation = geocode.reverse(position["lat"], position["lon"])
    del st.session_state.addressSearch


def forgetMyLocation():
    """Searchbox callback: a picked or cleared address replaces the located one."""
    st.session_state.myLocation = None


def moveSortCard(i, step):
    """▲/▼ callback: swap the sort order card at place i with its neighbour step (-1 or 1) places away."""
    cards = st.session_state.sortCards
    cards[i], cards[i + step] = cards[i + step], cards[i]


def sortCards():
    """
    The Sort Order section's cards, one per sort metric in their order: a checkbox to rank on it, ▲/▼ to move it and, while
    checked, which direction is better and (for counts that vary by a few) a bucket size. School metrics stay checked and
    higher-is-better.
    :return: tuple (order: list of (key, higher is better, bucket) of the checked metrics, in card order; slots: dict of
             key -> st.empty, where a checked metric says why it's left out)
    """
    cards = st.session_state.setdefault("sortCards", list(SORT_METRICS))  # keys, in card order
    order, slots = [], {}
    for i, key in enumerate(cards):
        with st.container(border=True):
            use, up, down = st.columns([8, 1, 1], vertical_alignment="center")
            used = use.checkbox(SORT_METRICS[key],
                                value = key == ranking.SCHOOL,
                                key = f"sortUse-{key}",
                                disabled = key == ranking.SCHOOL,  # the tiers start from the Snapshot metrics
                                persist_state = "session",
                                )
            up.button("▲", key=f"sortUp-{key}", on_click=moveSortCard, args=(i, -1), type="tertiary", disabled=not i)
            down.button("▼",
                        key = f"sortDown-{key}",
                        on_click = moveSortCard,
                        args = (i, 1),
                        type = "tertiary",
                        disabled = i == len(cards) - 1,
                        )
            if not used:
                continue  # collapsed to its name and arrows
            higher = st.segmented_control("Direction",
                                          list(DIRECTIONS),
                                          default = key in HIGHER_BETTER,
                                          required = True,
                                          format_func = DIRECTIONS.get,
                                          key = f"sortHigher-{key}",
                                          label_visibility = "collapsed",
                                          disabled = key == ranking.SCHOOL,
                                          persist_state = "session",
                                          )
            bucket = st.slider("Bucket size (counts)", 0, MAX_COUNT_BUCKET, 0,
                               help = "Floor counts into buckets this wide (5 → 0-4, 5-9, …) so near-equal schools tie; 0 = off",
                               key = f"sortBucket-{key}",
                               persist_state = "session",
                               ) if key in BUCKETED else 0
            slots[key] = st.empty()
            order.append((key, higher, bucket))
    return order, slots


def searchPage():
    """Search page: filters, address search, map and tiered school cards."""
    with st.sidebar:  # every filter keeps its value for the session, so a trip to the Compare page doesn't reset it
        st.header("Filters")
        with st.expander("School type", expanded=True):
            types = {code for label, code in SCHOOL_TYPES.items()
                     if st.checkbox(label, value=label in DEFAULT_TYPES, key=f"type-{code}", persist_state="session")}

        with st.expander("Grades", expanded=True):
            bands = [b for b in GRADE_BANDS if st.checkbox(b, value=b == "Grades 1–5", key=f"band-{b}", persist_state="session")]

        zoneSlot = st.container()  # placeholder: the zone checkboxes need the area, which is only known after the search
        with st.container(border=True):
            includeNeighbors = st.toggle("Include neighbouring districts",
                                         value = False,
                                         key = "includeNeighbors",
                                         persist_state = "session",
                                         )
            tolerance = 0
            if includeNeighbors:
                tolerance = st.slider("Neighbour tolerance (metres)", 0, 100, 10,
                                      help = "How far apart two boundaries may be and still touch",
                                      key = "tolerance",
                                      persist_state = "session",
                                      )
        with st.expander("Transit", expanded=True):
            modes = [m for m, label in TRANSIT_LABELS.items()
                     if st.toggle(f"Show {label}", value=False, key=f"transit-{m}", persist_state="session")]
            showSchoolBus = st.toggle("Show school yellow buses", value=False, key="showSchoolBus", persist_state="session")
        with st.expander("Safety", expanded=True):
            showPolice = st.toggle("Show police precincts", value=False, key="showPolice", persist_state="session")
            hasKey = speedCameras.geoclientKey() != ""  # without one the toggle is greyed out, keeping its stored value
            showSpeedCameras = st.toggle("Show speed cameras",
                                         value = False,
                                         help = ("School-zone speed cameras, coloured by this fiscal year's tickets" if hasKey
                                                 else "Needs a NYC Geoclient key (free at api-portal.nyc.gov) in the"
                                                      f" {speedCameras.KEY_VARIABLE} environment variable"),
                                         key = "showSpeedCameras",
                                         persist_state = "session",
                                         disabled = not hasKey,
                                         ) and hasKey
            cameraStatus = st.container()  # the speed cameras' download progress, drawn after the map
            crashMonths = None  # None: crashes hidden
            if st.toggle("Show pedestrian crashes", value=False, key="showCrashes", persist_state="session"):
                crashMonths = st.slider("Months of crash history", 1, crashes.MAX_MONTHS, DEFAULT_CRASH_MONTHS,
                                        help = "Show crashes that hurt or killed a pedestrian in this many recent months",
                                        key = "crashMonths",
                                        persist_state = "session",
                                        )
            crimeDateText = crimeDates(datetime.date.today())
            showCrimes = st.toggle("Crimes Reported",
                                   value = False,
                                   help = f"Felonies and misdemeanors reported to the NYPD within {crime.RADIUS} m of each"
                                          f" school, {crimeDateText} (the NYPD's year-to-date data, published quarterly)",
                                   key = "showCrimes",
                                   persist_state = "session",
                                   )
        headlineSlot = st.container()  # placeholder: the metric choices come from the ranked schools, known after the search
        with st.expander(label='Advanced Comparison Settings'):  # groups the ranking controls visually
            bucket = st.slider("Bucket size (percentage points)", 0, ranking.MAX_BUCKET, 0,
                               help = "Round values into buckets (5 → 100-95%, 95-90%, …) so near-equal schools tie; 0 = off",
                               key = "bucket",
                               persist_state = "session",
                               )
            byHeading = st.toggle("Average scores within a heading",
                                  value = False,
                                  help = "Rank on each Snapshot heading's average (e.g. Math, Attendance), not every metric",
                                  key = "byHeading",
                                  persist_state = "session",
                                  )
            speedCameraCitywide = st.toggle("Compare speed cameras citywide",
                                            value = False,
                                            help = "Colour and rank speed cameras against every camera in the city, not just the"
                                                   " searched area's borough (needs Show speed cameras on). The first time"
                                                   " locates every camera in the city, which takes a few minutes",
                                            key = "speedCameraCitywide",
                                            persist_state = "session",
                                            disabled = not showSpeedCameras,
                                            ) and showSpeedCameras
            crimeCitywide = st.toggle("Compare crimes citywide",
                                      value = True,
                                      help = "Scale the crime bars to the most near any school in the city, not just the"
                                             " schools on the map (needs Crimes Reported on)",
                                      key = "crimeCitywide",
                                      persist_state = "session",
                                      disabled = not showCrimes,
                                      )
            crashCitywide = st.toggle("Compare pedestrian crashes citywide",
                                      value = True,
                                      help = "Colour crash places against the city's worst place, not just the searched area's"
                                             " (needs Show pedestrian crashes on)",
                                      key = "crashCitywide",
                                      persist_state = "session",
                                      disabled = crashMonths is None,
                                      )
            tierPool = " citywide" if st.toggle("Rank schools citywide",
                                                value = False,
                                                help = "Rank each tab against every school of the selected types and grades in"
                                                       " the city, not just the searched area; the area's schools keep their"
                                                       " citywide tier numbers. The first time downloads every school's"
                                                       " Snapshot in the city, which takes several minutes",
                                                key = "tierCitywide",
                                                persist_state = "session",
                                                ) else ""  # after each tier number
            st.divider()
            st.markdown("**Sort Order**")
            st.caption("Checked metrics join the Snapshot metrics in the tiers; within a tier, schools sort by the checked"
                       " metrics from the top card down")
            order, sortSlots = sortCards()
        with st.expander(label="Advanced Settings"):
            target = None  # None: no suggestions
            if st.toggle("Suggest a smaller Tier 1",
                         value = True,
                         help = "When the open tab's Tier 1 has more schools than this, look for bucket and averaging settings"
                                " that shrink it",
                         key = "suggestTiers",
                         persist_state = "session",
                         ):
                target = st.slider("Largest Tier 1 before suggesting", 1, 20, TIER_TARGET,
                                   key = "tierTarget",
                                   persist_state = "session",
                                   )

    if "tierToast" in st.session_state:  # left by the Tier 1 suggestion's Apply button
        st.toast(st.session_state.pop("tierToast"))
    myLocation = st.session_state.get("myLocation")  # set by the locate button's callback, before this rerun
    search, locate = st.columns([6, 1], vertical_alignment="center")
    with search:
        location = streamlit_searchbox.st_searchbox(geocode.suggest,  # NYC GeoSearch type-ahead; returns the picked location dict
                                                    placeholder = "Your address, e.g. 280 Albany Ave, Brooklyn",
                                                    default_searchterm = myLocation["label"] if myLocation is not None else "",
                                                    submit_function = lambda _picked: forgetMyLocation(),  # a picked address wins
                                                    reset_function = forgetMyLocation,  # so does clearing the box
                                                    key = "addressSearch",
                                                    )
    with locate:
        located = locateButton(key="locateButton", on_position_change=useMyLocation, on_error_change=lambda: None)
    if located.error is not None:
        st.warning(f"Couldn't get your location: {located.error}")
    location = location if location is not None else myLocation
    levels = {BAND_LEVEL.get(b, "elementary") for b in bands} - {None}
    area = findArea(location["lat"], location["lon"], tolerance, levels, includeNeighbors) if location is not None else None
    if location is not None and area is None:
        st.error(f"{location['label']} is not inside a NYC school district.")
    if area is None:
        st.pydeck_chart(pdk.Deck(layers = [],  # map layers need a searched area
                                 initial_view_state = NYC_VIEW,
                                 tooltip = TOOLTIP,
                                 ),
                        height = 600,
                        )
        st.stop()

    year = snapshot.latestYear()
    with st.spinner("Finding schools and fetching their Snapshots (first search in an area takes a minute)…"):
        schools = candidates(area, types, bands)
        bus = loadSchoolBus() if showSchoolBus else None  # yellow-bus data is downloaded only when shown
        codes = {c for b in bands for c in GRADE_BANDS[b]}
        sizes, counts = loadClassSize(datetime.date.today()), loadConstituents(datetime.date.today())
        for s in schools:
            s["bus"] = busLines(s, codes, bus, (location["lat"], location["lon"])) if showSchoolBus else []  # cards and map
            s["constituents"] = constituentLines(s, bands, counts)  # students and teachers, on the cards and the map
            s["classSize"] = classSizeLines(s, bands, sizes)  # plain text, for the map tooltip
            s["classSizeHtml"] = classSizeLines(s, bands, sizes, markup=True)  # for the cards
        months = crashMonths if crashMonths is not None else DEFAULT_CRASH_MONTHS  # crash history the sort order counts
        cameraCounties = list(speedCameras.BOROUGHS) if tierPool else areaCounties(area)  # cameras near the ranked schools
        measures, sortStatus = sortMeasures([k for k, _h, _b in order if k != ranking.SCHOOL], bands, months, cameraCounties)
        order = tuple(o for o in order if o[0] not in sortStatus)  # left out until their data is there
        crashKey = months if "crashes" in measures else None  # crash history, as far as the ranking depends on it
        if not tierPool:
            ranked = rankSchools(schools, year, {s["locationCode"]: {k: m(s) for k, m in measures.items()} for s in schools},
                                 bucket / 100, byHeading, order)
        else:
            values = loadCityValues(tuple(sorted(types)), tuple(bands), crashKey, tuple(measures), measures)
            fetched = {}  # done and total Snapshots fetched; written by the worker, read by waitFor each second
            ranked = waitFor(lambda: loadCityRanking(year, tuple(sorted(types)), tuple(bands), bucket / 100, byHeading, order,
                                                     crashKey, values,
                                                     lambda done, total: fetched.update(done=done, total=total),
                                                     ),
                             "Ranking schools citywide (the first time downloads every school's Snapshot in the city, which"
                             " takes several minutes)",
                             status = lambda: f" · {fetched['done']:,} / {fetched['total']:,} Snapshots" if fetched else "",
                             )
        tabs, unranked = ranking.areaTiers(*ranked, schools)
    for key, why in sortStatus.items():
        sortSlots[key].caption(SORT_STATUS[why])

    definitions = {m["key"]: m["label"] for tiers in tabs.values() for e in tiers[0][:1] for m in e["metrics"]}
    with headlineSlot:
        headline = st.multiselect("Headline metrics (map hover)",
                                  list(definitions),
                                  default = [k for k in HEADLINE if k in definitions],
                                  format_func = lambda k: shortLabel(k, definitions[k]),
                                  help = "Show these school metrics in an on-hover pop-up on the map",
                                  )
    with zoneSlot:
        shownLevels = {level for level in LEVEL_COLORS
                       if level in area["zones"] and st.toggle(f"Show {level} zones", value=True)}

    layers = loadLayers()
    districts = [mapFeature(f, n) for f, n in zip(layers["district"]["features"], layers["district"]["numbers"])]
    mapLayers = [polygonLayer(byDistrict(districts, area["neighbors"])),
                 polygonLayer(byDistrict(districts, {area["district"]}), layers["district"]["colors"][area["district"]])]
    for level in shownLevels:
        zone, layer = area["zones"][level], layers[level]
        mapLayers += [polygonLayer([mapFeature(layer["features"][i], layer["districts"][i], level) for i in zone["neighbors"]],
                                   dashed = True,
                                   ),
                      polygonLayer([mapFeature(layer["features"][zone["mine"]], layer["districts"][zone["mine"]], level)],
                                   LEVEL_COLORS[level],
                                   dashed = True,
                                   )]
    tabCodes = list(tabs) + (["Unranked"] if unranked else [])
    labels = [f"{snapshot.TAB_NAMES[t]} ({sum(map(len, tabs[t]))})" if t in tabs else f"Unranked ({len(unranked)})"
              for t in tabCodes]
    active = tabCodes[labels.index(activeTabLabel(labels))] if labels else None  # the map shows only this tab's schools
    shown = unranked if active == "Unranked" else [e["school"] for tier in tabs.get(active, []) for e in tier]
    tabEntries = {e["school"]["locationCode"]: [e] for tier in tabs.get(active, []) for e in tier}  # tiers in this tab
    signature = ((active, location["label"], tuple(sorted(types)), tuple(bands), includeNeighbors, tolerance, bucket, byHeading,
                  tierPool, target, order, crashKey)
                 if target is not None and active in tabs else None)  # what a Tier 1 search depends on
    tierSearch(signature,
               pool = ranked[0].get(active),
               tiers = tabs.get(active),
               definitions = loadSnapshotMeta(year)[1].get(active),
               bucket = bucket,
               byHeading = byHeading,
               target = target,
               order = order,
               )
    if "tierSuggestion" in st.session_state:
        tierDialog(snapshot.TAB_NAMES[active], st.session_state.pop("tierSuggestion"))
    elif not st.session_state.get("tierSearch", {"done": True})["done"]:  # a search is running
        pollTierSearch()
    crashMarkers, crashLegend = crashLayers(crashMonths, area["union"], crashCitywide)
    cameraMarkers, cameraLegend, missingCameras = speedCameraLayers(showSpeedCameras, speedCameraCitywide, area)
    if sortStatus.get("speedCameras") == "loading":  # the sort order waits for these boroughs' cameras too
        data = loadSpeedCameraData(datetime.date.today())
        missingCameras = sorted(set(missingCameras) | {c for c in cameraCounties if db.get(cameraKey(data, c)) is None})
    mapLayers += (transitLayers(modes, area["union"], location, shown) + crashMarkers + cameraMarkers  # under the schools
                  + policeLayers(showPolice, area["union"], location))
    byPlace = {}  # (lat, lon) -> the schools there; several schools often share one building
    for s in shown:
        byPlace.setdefault((s["lat"], s["lon"]), []).append(s)
    points = [mapPoint(group, tabEntries, set(headline), SCHOOL_KINDS[active], tierPool) for group in byPlace.values()]
    crimeMarkers, crimeLegend = crimeLayers(showCrimes, points, crimeDateText, crimeCitywide)
    mapLayers += crimeMarkers  # under the schools' dots
    mapLayers += [pdk.Layer("ScatterplotLayer",
                            points,
                            id = "schools",
                            get_position = ["lon", "lat"],
                            get_fill_color = "color",
                            get_radius = 60,
                            radius_min_pixels = 5,
                            stroked = True,
                            get_line_color = [255, 255, 255],
                            line_width_min_pixels = 1,
                            pickable = True,
                            ),
                  pdk.Layer("IconLayer",  # the address itself, as a house
                            [{**location, "icon": HOME_ICON}],
                            get_position = ["lon", "lat"],
                            get_icon = "icon",
                            get_size = 28,
                            ),
                  ]
    deck = pdk.Deck(layers = mapLayers,
                    initial_view_state = pdk.ViewState(latitude=location["lat"], longitude=location["lon"], zoom=12),
                    tooltip = TOOLTIP,
                    )
    event = st.pydeck_chart(deck, height=600, on_select="rerun", selection_mode="single-object", key=f"map-{location['label']}")
    clicked = event.selection.objects.get("schools", [])
    selected = clicked[0]["code"] if clicked else None
    neighborText = f"neighbours {sorted(area['neighbors'])}" if area["neighbors"] else "neighbouring districts excluded"
    st.caption(tierLegend(tabs.get(active, []), tierPool), unsafe_allow_html=True)
    for legend in (crashLegend, cameraLegend, crimeLegend):
        if legend:
            st.caption(legend, unsafe_allow_html=True)
    st.caption(f"{location['label']} · District {area['district']} · {neighborText} · {len(schools)} schools "
               f"({len(shown)} on the map, from the selected tab) · "
               f"Snapshot {year}")

    if not tabCodes:
        st.info("No schools match these filters.")
        loadMissingCameras(missingCameras, cameraStatus)
        st.stop()
    for label, tab, container in zip(labels, tabCodes, st.tabs(labels, key=TABS_KEY, on_change="rerun")):
        with container:
            if tab == "Unranked":
                found = findSchoolBox(tab, unranked)
                for s in (s for s in unranked if found is None or s["locationCode"] == found):
                    with st.container(border=True):
                        st.markdown(schoolHeader(s), unsafe_allow_html=True)
                        st.caption(schoolDetails(s))
                        schoolCaptions(s)
                        st.caption(f"**Not ranked:** {' '.join(s['reasons'])}")
                continue
            entries = [e for tier in tabs[tab] for e in tier]
            search, button = st.columns([5, 1], vertical_alignment="center")
            with search:
                found = findSchoolBox(tab, [e["school"] for e in entries])
            chosen = [e for e in entries if st.session_state.get(compareKey(tab, e["row"]["dbn"]))]  # last run's checkboxes
            tooMany = len(chosen) > len(COMPARE_COLORS)
            if chosen and button.button(f"Compare ({len(chosen)})",
                                        key = f"compareButton-{tab}",
                                        disabled = tooMany,
                                        help = f"Compare at most {len(COMPARE_COLORS)} schools" if tooMany else None,
                                        ):
                compareDialog(chosen)
            for tier in tabs[tab]:
                shown = [e for e in tier if found is None or e["school"]["locationCode"] == found]
                if not shown:
                    continue
                n = tier[0]["tier"]  # citywide tiers can start deep and skip numbers
                isOpen = tier[0]["rank"] == 1 or found is not None or any(e["school"]["locationCode"] == selected for e in tier)
                with st.expander(f"Tier {n}{tierPool}: {len(tier)} schools",
                                 expanded = isOpen,
                                 key = f"{tab}-{n}-{selected}-{found}",
                                 ):
                    with st.container(height=TIER_HEIGHT if len(shown) > 1 else "content"):
                        for e in shown:
                            renderCard(e, year, months)
    loadMissingCameras(missingCameras, cameraStatus)  # last, so the whole page stays on screen while they download


def afterRefresh():
    """Run on the refresh thread after each refresh: drop Streamlit's in-memory caches, then refill them from the database."""
    st.cache_data.clear()
    st.cache_resource.clear()  # also startRefresh's entry: refresh.startOnce keeps a second thread from starting
    today = datetime.date.today()
    for loader, args in ((loadLayers, ()), (loadTransit, ("subway",)), (loadTransit, ("bus",)), (loadPolice, ()),
                         (loadPrecinctShapes, ()), (loadDirectory, ()), (loadCrashes, (today,)), (loadCrime, (today,)),
                         (loadSchoolBus, ()), (loadClassSize, (today,)), (loadConstituents, (today,)),
                         (loadSpeedCameraData, (today,))):  # not loadCityRanking: it depends on the visitor's choices
        refresh.attempt(loader, *args)


@st.cache_resource
def startRefresh():
    """Start the daily data refresh on a background thread, once per server process (on its first page load)."""
    refresh.startOnce(lambda: refresh.loop(afterRefresh))


st.set_page_config(page_title="NYC School Selection", layout="wide")
startRefresh()
st.navigation([st.Page(searchPage, title="Search", icon="🔎", default=True),
               st.Page(comparePage, title="Compare Schools", icon="📊"),
               ]).run()
