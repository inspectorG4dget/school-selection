"""NYC School Quality Snapshot (tools.nycenet.edu/snapshot): index of reports, metric definitions and per-school values."""
import csv
import datetime
import io
import re

import requests

import db

SITE = "https://tools.nycenet.edu"
API = f"{SITE}/api/v1/data/school/app/snapshot/all"  # /{year}/{dbn}/{reportType} -> list of {varname, value}
FIRST_YEAR = 2017  # oldest Snapshot year published
TABS = {"Elementary": ["ES"], "Middle": ["MS"], "K-8": ["ES", "MS"], "High School": ["HS"],  # index school_type -> tabs
        "High School Transfer": ["HST"], "D75": ["D75"], "K-1": ["EC"], "K-2": ["EC"], "K-3": ["EC"]}
TAB_NAMES = {"ES": "Elementary", "MS": "Middle", "HS": "High School", "HST": "Transfer HS", "EC": "Early Childhood",
             "D75": "District 75"}
RATING_TYPES = ("MetricRatingGroup", "MetricRatingGrid")  # 1-4 ratings with no city comparison


def schoolIndex(year):
    """Return the Snapshot index for a year as dicts with dbn, report_type, school_type, school (None if unpublished)."""
    text = db.cachedGet(f"snapshotIndex:{year}", f"{SITE}/vue-assets/static/data/sqs/{year}/school_info.csv", text=True)
    return None if text is None else list(csv.DictReader(io.StringIO(text)))


def fetch(year, dbn, reportType, skipErrors=False):
    """
    Return one school's Snapshot as {varname: value string}; empty when the school has no such report.
    :param year: int. Snapshot year
    :param dbn: str. the school's DBN
    :param reportType: str. e.g. EMS or HS
    :param skipErrors: bool. True returns an empty Snapshot (not cached, so retried later) when the server keeps failing
    :return: dict of str -> str
    :raises requests.HTTPError: when the server keeps failing (5xx) or refuses the request, unless skipErrors
    """
    try:
        rows = db.cachedGet(f"snapshot:{year}:{dbn}:{reportType}", f"{API}/{year}/{dbn}/{reportType}")
    except requests.HTTPError as e:
        if not skipErrors:
            raise e
        return {}
    return {r["varname"]: r["value"] for r in rows}


def latestYear():
    """Return the newest year whose index exists and whose reports are already released (not embargoed)."""
    answer = None if db.forced("latestYear") else db.get("latestYear")  # the weekly refresh re-detects it
    if answer is not None:
        return answer
    for answer in range(datetime.date.today().year + 1, FIRST_YEAR - 1, -1):
        index = schoolIndex(answer)
        if index and fetch(answer, index[0]["dbn"], index[0]["report_type"]):
            break
    db.put("latestYear", answer)
    return answer


def pageUrl(year, dbn, reportType):
    """Return the human-readable Snapshot page for a school's report."""
    return f"{SITE}/snapshot/{year}/{dbn}/{reportType}/"


def layoutUrl(year):
    """Find the (content-hashed) layout_metadata TSV of a year by reading the Snapshot app's JavaScript bundle."""
    shell = db.cachedGet("snapshotShell", f"{SITE}/snapshot/{year}/", text=True)
    bundle = re.search(r"/vue-assets/static/js/app\.[0-9a-f]+\.js", shell).group(0)
    bundle = db.cachedGet(f"snapshotBundle:{bundle}", f"{SITE}{bundle}", text=True)
    return f"{SITE}/vue-assets/{re.search(rf'static/meta/sqs/{year}/layout_metadata\.[0-9a-f]+\.tsv', bundle).group(0)}"


def clean(text):
    """Strip HTML tags, {{placeholders}}, quotes and anything after a ';' or ':' from layout display text."""
    return re.split(r"[;:]", re.sub(r"<[^>]+>|\{\{[^}]*\}\}|\"", "", text))[0].strip()


def parseValue(text):
    """Convert a Snapshot value to a float: '87%' -> 0.87, '0.65' -> 0.65, '3' -> 3.0; suppressed values -> None."""
    text = str(text).strip()
    try:
        return float(text[:-1]) / 100 if text.endswith("%") else float(text)
    except ValueError:
        return None


def metricDefinitions(year):
    """
    Derive the ranking metrics of every layout from the Snapshot's own layout metadata.
    A metric is an all-students school value shown as a big number, a survey bar, a 1-4 rating, or a described value
    (e.g. attendance); subgroup splits, demographics and lists are skipped. Every Snapshot metric is higher-is-better
    ("chronic_absent" is in fact the share of students with >90% attendance).
    :param year: int. Snapshot year
    :return: dict of layout code (ES, MS, K-8, HS, HST, EC, D75) -> list of dicts with key, label, cityKey and heading (or None)
    """
    rows = csv.DictReader(io.StringIO(db.cachedGet(f"layout:{year}", layoutUrl(year), text=True)), delimiter="\t")
    answer, components, heading, description = {}, {}, {}, {}
    for r in rows:
        layout, kind, slot = r["school_type"], r["component_type"], r["component_slot"]
        column, text = r["value_colname"], r["display_text"]
        if r["tab_code"] == "INFO" or r["group_name"].endswith("-hidden"):
            continue
        if kind == "GroupHeading" and not slot:  # e.g. "Safety"; sub-headings are generic ("Results from the NYC School Survey")
            heading[layout] = clean(text)
            continue
        if kind == "Description" and not slot:
            description[layout] = clean(text)
            continue
        component = components.setdefault((layout, r["tab_code"], r["group_name"], r["component_index"]), {})
        isCity = slot in ("city_value", "desc_value_city") or (slot.startswith("main_val") and column.startswith("city_"))
        if isCity:
            component["cityKey"] = column
            continue
        isMetric = (slot == "school_value" or (slot.startswith("main_val") and kind == "MetricVizCompBarsSurvey")
                    or (kind in RATING_TYPES and slot.startswith("rating_value"))
                    or (kind == "Description" and slot == "desc_value" and column.startswith("val_")))
        if not isMetric or any(m["key"] == column for m in answer.get(layout, [])):
            continue
        label = [heading.get(layout), description.get(layout) if kind not in ("MetricBignum", "MetricSmallnumD75") else None,
                 clean(text)]
        metric = {"key": column, "label": " — ".join(dict.fromkeys(p for p in label if p)), "cityKey": None,
                  "heading": heading.get(layout)}  # e.g. "Safety"; None before the layout's first heading
        component.setdefault("metrics", []).append(metric)
        answer.setdefault(layout, []).append(metric)
    for component in components.values():  # attach each component's city value to its (single) school metric
        for metric in component.get("metrics", []) if "cityKey" in component else []:
            metric["cityKey"] = component["cityKey"]
    return answer
