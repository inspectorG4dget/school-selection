"""Unit tests for Snapshot parsing: value conversion, label cleaning and metric extraction from layout metadata."""
import pytest
import requests

import snapshot

HEADER = "\t".join(["school_type", "tab_code", "col_num", "group_name", "component_index", "component_type",
                    "component_slot", "value_colname", "display_text"])
LAYOUT = "\n".join([HEADER,
                    "ES\tINFO\t1\tgen\t1\tMetricDescColon\twebsite\twebsite_es\tSchool website:",
                    "ES\tIP\t1\tperf\t1\tGroupHeading\t\t\tEnglish",
                    "ES\tIP\t1\tperf\t2\tMetricBignum\tschool_value\tval_prof_pct_ela_all\tof students <b>met</b> standards",
                    "ES\tIP\t1\tperf\t2\tMetricBignum\tcity_value\tcavg_prof_pct_ela_all\t",
                    "ES\tIP\t1\tperf\t3\tDescription\t\t\tWhat percentage of families say {{desc_value}} things?",
                    "ES\tIP\t1\tperf\t4\tMetricVizCompBarsSurvey\tmain_val_0\tp_q1_p_raw\t",
                    "ES\tIP\t1\tperf\t4\tMetricVizCompBarsSurvey\tmain_val_1\tcity_p_q1_p_raw\t",
                    "ES\tIP\t1\tperf\t5\tMetricRatingGroup\trating_value_1\tprte_lre_all\t",
                    "ES\tIP\t1\tperf\t6\tMetricVizCompBars\tmain_val_1\tval_prof_pct_ela_allea\t",
                    "ES\tSS\t1\tattendance\t1\tDescription\t\t\tStudent attendance: {{desc_value}}",
                    "ES\tSS\t1\tattendance\t1\tDescription\tdesc_value\tval_attendance_k8_all\t",
                    "ES\tSS\t1\tsecret-hidden\t1\tMetricBignum\tschool_value\tval_hidden\thidden",
                    ])


def testParseValue():
    """Percent strings, fractions and ratings become floats; suppressed values become None."""
    assert [snapshot.parseValue(v) for v in ["87%", "0.65", "3", "N/A", "<1%", ""]] == [0.87, 0.65, 3.0, None, None, None]


def testClean():
    """HTML, placeholders and anything after ':' or ';' are removed."""
    assert snapshot.clean("Student attendance: {{desc_value}} <span>x</span>") == "Student attendance"


def testMetricDefinitions(monkeypatch):
    """Big numbers, survey bars, ratings and described values are metrics; subgroups, INFO and hidden groups are not."""
    monkeypatch.setattr(snapshot, "layoutUrl", lambda _year: "layout-url")
    monkeypatch.setattr(snapshot.db, "cachedGet", lambda _key, _url, params=None, text=False: LAYOUT)
    metrics = snapshot.metricDefinitions(2025)["ES"]
    assert [(m["key"], m["cityKey"]) for m in metrics] == [("val_prof_pct_ela_all", "cavg_prof_pct_ela_all"),
                                                           ("p_q1_p_raw", "city_p_q1_p_raw"),
                                                           ("prte_lre_all", None),
                                                           ("val_attendance_k8_all", None),
                                                           ]
    assert metrics[0]["label"] == "English — of students met standards"
    assert metrics[1]["label"] == "English — What percentage of families say  things?"
    assert metrics[0]["heading"] == "English"


def testFetchSkipsServerErrors(monkeypatch):
    """A report the server keeps failing on (500) is an empty Snapshot when skipping errors, and raises otherwise."""
    def failing(_key, url):
        """The Snapshot API answering 500, after db.cachedGet's retries."""
        raise requests.HTTPError(f"500 Server Error: INTERNAL SERVER ERROR for url: {url}")
    monkeypatch.setattr(snapshot.db, "cachedGet", failing)
    assert snapshot.fetch(2025, "15K001", "EMS", skipErrors=True) == {}
    with pytest.raises(requests.HTTPError):
        snapshot.fetch(2025, "15K001", "EMS")
