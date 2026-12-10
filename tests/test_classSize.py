"""
Unit tests for classSize, on the real InfoHub class size page and the rows of a few schools from the newest school-level
workbook, saved once to DataFiles/testData/.
"""
import io
import os

import openpyxl
import pytest
import requests

import classSize
import db

TEST_DATA = os.path.join(os.path.dirname(db.DBPATH), "testData")  # never cleared by the app's Refresh button
SCHOOLS = {"01M015", "01M020", "27Q042", "24Q058", "02M475", "01M034",  # K-5, bridges, 6 + MS, 6 only, HS, MS with AIS,
           "01M140"}  # K-8 special classes
SHEETS = ["K-5 Average", "MS HS Average"]


def download(url):
    """The body of url, as bytes."""
    response = requests.get(url, headers=db.HEADERS, timeout=db.TIMEOUT)
    response.raise_for_status()
    return response.content


@pytest.fixture(scope="module")
def samplePage():
    """HTML of the class size reports page, downloaded the first time only."""
    infilepath = os.path.join(TEST_DATA, "class-size-reports.html")
    if not os.path.exists(infilepath):
        os.makedirs(TEST_DATA, exist_ok=True)
        with open(infilepath, "wb") as outfile:
            outfile.write(download(classSize.PAGE))
    with open(infilepath) as infile:
        return infile.read()


@pytest.fixture(scope="module")
def sampleBook(samplePage):
    """The newest school-level workbook's average sheets, cut down to SCHOOLS' rows the first time; as .xlsx bytes."""
    infilepath = os.path.join(TEST_DATA, "class-size-school.xlsx")
    if not os.path.exists(infilepath):
        book = openpyxl.load_workbook(io.BytesIO(download(classSize.newestReport(samplePage)["url"])), read_only=True)
        trimmed = openpyxl.Workbook()
        trimmed.remove(trimmed.active)
        for name in SHEETS:
            sheet, rows = trimmed.create_sheet(name), book[name].iter_rows(values_only=True)
            sheet.append(next(rows))  # header
            for r in (r for r in rows if r[0] in SCHOOLS):
                sheet.append(r)
        trimmed.save(infilepath)
    with open(infilepath, "rb") as infile:
        return infile.read()


@pytest.fixture(scope="module")
def raw(sampleBook):
    """Sheet name -> the sample's rows as dicts, read straight from the workbook."""
    book = openpyxl.load_workbook(io.BytesIO(sampleBook), read_only=True)
    return {name: list(classSize.records(book[name])) for name in SHEETS}


def testNewestReport(samplePage):
    """The first-listed school workbook of the latest school year is picked, as an absolute URL with a readable label."""
    links = list(classSize.LINK.finditer(samplePage))
    newest = max(m.group(3) for m in links)
    report = classSize.newestReport(samplePage)
    first = next(m for m in links if m.group(3) == newest)
    assert report["url"] == f"https://infohub.nyced.org{first.group(1)}"
    assert report["label"] == f"{first.group(2).title()} {newest}–{first.group(4)}"


def testParseWorkbook(sampleBook, raw):
    """
    Only single-grade K-5 homerooms and non-AIS MS/HS core-subject classes are kept, with their student and class counts;
    grade-6 homerooms only where the school has no MS rows.
    """
    rows = classSize.parseWorkbook(sampleBook)
    assert set(rows) == {dbn[2:] for dbn in SCHOOLS}
    grades = {code: {r[0] for r in rows[code]} for code in rows}
    assert grades["M015"] == {"0K", "01", "02", "03", "04", "05"}  # cluster (specials) rows dropped, K renamed 0K
    assert not any(g.startswith("Bridge") for g in grades["M020"]) and grades["M020"] & {"0K", "01"}
    assert "06" not in grades["Q042"] and "MS" in grades["Q042"]  # its 6th graders are in the MS core-subject rows
    assert "06" in grades["Q058"] and "MS" not in grades["Q058"]  # no MS rows: grade-6 homerooms are all there is
    for dbn in ("02M475", "01M034"):  # a high school, and a middle school with AIS groups
        core = [r for r in raw["MS HS Average"]
                if r["DBN"] == dbn and r["Department"] in classSize.CORE and not r["Subject"].endswith("AIS")]
        totals = [sum(r[k] for r in core) for k in ("Number of Students", "Number of Classes")]
        assert [sum(r[i] for r in rows[dbn[2:]] if r[0] in ("MS", "HS")) for i in (2, 3)] == totals
    assert any(r["Subject"].endswith("AIS") for r in raw["MS HS Average"] if r["DBN"] == "01M034")  # left out of its totals
    special = [r for r in raw["K-5 Average"] if r["DBN"] == "01M140" and r["Grade Level"] == classSize.COMBINED]
    assert {tuple(r[1:]) for r in rows["M140"] if r[0] == classSize.COMBINED} == {
        (r["Program Type"], r["Number of Students"], r["Number of Classes"]) for r in special if r["Subject"] == "Official Class"}
    assert any(r["Subject"] != "Official Class" for r in special)  # its 'Cluster - SC' specials, left out


def testAverages(sampleBook):
    """Per program, total students over total classes of the selected grades; MS and HS rows match any grade of their band."""
    rows = classSize.parseWorkbook(sampleBook)
    for code, codes in (("M015", {"0K"}), ("M015", {"01", "02", "03", "04", "05"}), ("Q042", {"06", "07", "08"}),
                        ("M475", {"09", "10", "11", "12"})):
        totals = {}
        for grade, program, students, classes in rows[code]:
            if grade in codes or codes & classSize.BANDS.get(grade, set()):
                totals[program] = [a + b for a, b in zip(totals.get(program, [0, 0]), [students, classes])]
        assert classSize.averages(rows[code], codes) == sorted(((p, s / c, c) for p, (s, c) in totals.items()),
                                                               key = lambda t: -t[2],
                                                               )
    assert classSize.averages(rows["Q042"], {"06"}) == classSize.averages(rows["Q042"], {"06", "07", "08"})  # one band
    assert classSize.averages(rows["M475"], {"0K"}) == []
    special = classSize.averages(rows["M140"], {classSize.COMBINED})
    assert special and all(p.startswith("SC ") for p, *_rest in special)  # only special classes, by ratio...
    elementary = classSize.averages(rows["M140"], {"0K", "01", "02", "03", "04", "05"})
    assert elementary and not any(p.startswith("SC") for p, *_rest in elementary)  # ...kept apart from every single grade


def testDescribe(sampleBook):
    """Every program in the sample is explained; SC ratios spell out their students, teachers and paraprofessionals."""
    assert all(classSize.describe(r[1]) for rows in classSize.parseWorkbook(sampleBook).values() for r in rows)
    assert classSize.describe("SC 12:1:1").endswith("12:1:1: at most 12 students, 1 teacher and 1 paraprofessional")
    assert classSize.describe("SC 12:1:4").endswith("at most 12 students, 1 teacher and 4 paraprofessionals")
    assert classSize.describe("SC 12:1").endswith("at most 12 students, 1 teacher and 0 paraprofessionals")
    assert classSize.describe("Something new") == ""


def testGeneralAverage(sampleBook):
    """Every class but the special ones weighs the same; a school with only special classes in the grades has none."""
    rows = classSize.parseWorkbook(sampleBook)
    grades = {"0K", "01", "02", "03", "04", "05"}
    found = [(a, c) for p, a, c in classSize.averages(rows["M140"], grades | {classSize.COMBINED}) if not p.startswith("SC")]
    assert classSize.generalAverage(rows["M140"], grades | {classSize.COMBINED}) == pytest.approx(
        sum(a * c for a, c in found) / sum(c for _a, c in found))
    assert any(p.startswith("SC") for p, *_rest in classSize.averages(rows["M140"], {classSize.COMBINED}))
    assert classSize.generalAverage(rows["M140"], {classSize.COMBINED}) is None  # special classes only
    assert classSize.generalAverage(rows["M475"], {"0K"}) is None
