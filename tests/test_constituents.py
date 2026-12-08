"""
Unit tests for constituents, on the real InfoHub pages and the rows of a few schools from the newest Demographic Snapshot and
staff report workbooks, saved once to DataFiles/testData/.
"""
import io
import os

import openpyxl
import pytest

import classSize
import constituents
import db
import test_classSize

TEST_DATA = os.path.join(os.path.dirname(db.DBPATH), "testData")  # never cleared by the app's Refresh button
SCHOOLS = {"01M015", "02M475", "06M173", "84K037"}  # elementary, high school (71M475 in the staff report: its prefix is
LOCATIONS = {d[2:] for d in SCHOOLS}  # the high-school superintendency), listed twice in the staff report, charter


def saved(name, fetch):
    """The bytes of DataFiles/testData/<name>, made by fetch() (which returns bytes) the first time only."""
    infilepath = os.path.join(TEST_DATA, name)
    if not os.path.exists(infilepath):
        os.makedirs(TEST_DATA, exist_ok=True)
        with open(infilepath, "wb") as outfile:
            outfile.write(fetch())
    with open(infilepath, "rb") as infile:
        return infile.read()


def trim(content, sheet, header):
    """A workbook with only the given sheet: its rows down to the header row, then those of LOCATIONS; as .xlsx bytes."""
    rows = openpyxl.load_workbook(io.BytesIO(content), read_only=True)[sheet].iter_rows(values_only=True)
    trimmed = openpyxl.Workbook()
    trimmed.remove(trimmed.active)
    kept = trimmed.create_sheet(sheet)
    for n, r in enumerate(rows, 1):
        if n <= header or r[0] is not None and r[0][2:] in LOCATIONS:
            kept.append(r)
    answer = io.BytesIO()
    trimmed.save(answer)
    return answer.getvalue()


@pytest.fixture(scope="module")
def samples():
    """Count name -> dict with page (HTML), the newest workbook's url and year, and book (its trimmed sheet, .xlsx bytes)."""
    answer = {}
    for name, (page, link, sheet, _column, header) in constituents.SOURCES.items():
        html = saved(f"{name}-page.html", lambda: test_classSize.download(page)).decode()
        report = constituents.newestLink(html, page, link)
        book = saved(f"{name}-sample.xlsx", lambda: trim(test_classSize.download(report["url"]), sheet, header))
        answer[name] = {"page": html, **report, "book": book}
    return answer


def raw(sample, name):
    """The sample sheet's rows under its header, as dicts."""
    _page, _link, sheet, _column, header = constituents.SOURCES[name]
    return list(classSize.records(openpyxl.load_workbook(io.BytesIO(sample["book"]), read_only=True)[sheet], header))


def testNewestLink(samples):
    """The link of the latest school year is picked, as an absolute URL, with that year written as the workbooks do."""
    for name, (_page, link, *_rest) in constituents.SOURCES.items():
        newest = max(link.finditer(samples[name]["page"]), key=lambda m: m.group(2))
        assert samples[name]["url"].startswith("https://") and samples[name]["url"].endswith(newest.group(1).rsplit("/", 1)[1])
        assert samples[name]["year"] == f"20{int(newest.group(2)) - 1}-{newest.group(2)}"
    assert samples["teachers"]["year"] <= samples["students"]["year"]  # the staff report trails the snapshot


def testCounts(samples):
    """
    Enrollment is the selected year's count per grade, adding up to the workbook's own total; teachers are the staff report's
    school-wide count, sub-header rows skipped.
    """
    _page, _link, sheet, columns, header = constituents.SOURCES["students"]
    students = constituents.counts(samples["students"]["book"], sheet, columns, samples["students"]["year"], header)
    rows = raw(samples["students"], "students")
    assert {code: sum(grades.values()) for code, grades in students.items()} == {
        r["DBN"][2:]: r["Total Enrollment"] for r in rows if r["Year"] == samples["students"]["year"]}  # no grade missed
    assert set(students) == LOCATIONS and len({r["Year"] for r in rows if r["DBN"] == "01M015"}) > 1
    year = samples["students"]["year"]
    assert students["M015"]["0K"] == next(r["Grade K"] for r in rows if r["DBN"] == "01M015" and r["Year"] == year)
    assert students["M475"]["09"] > 0 and students["M475"]["0K"] == 0  # a high school: grades 9-12 only
    assert sum(constituents.counts(samples["students"]["book"], sheet, columns, "2021-22", header)["M015"].values()) == next(
        r["Total Enrollment"] for r in rows if r["DBN"] == "01M015" and r["Year"] == "2021-22")
    _page, _link, sheet, columns, header = constituents.SOURCES["teachers"]
    teachers = constituents.counts(samples["teachers"]["book"], sheet, columns, samples["teachers"]["year"], header)
    rows = [r for r in raw(samples["teachers"], "teachers") if r["DBN"] is not None]
    assert teachers == {r["DBN"][2:]: {"all": r["Teachers"]} for r in rows}
    assert set(teachers) == LOCATIONS - {"K037"}  # no charter school in the staff report
    assert all(isinstance(n, int) and n > 0
               for n in [t["all"] for t in teachers.values()] + [sum(g.values()) for g in students.values()])


def testLatest(samples, monkeypatch):
    """latest picks each page's newest workbook and returns its year and counts, both cached through db."""
    pages = {page: samples[name]["page"].encode() for name, (page, *_rest) in constituents.SOURCES.items()}
    books = {samples[name]["url"]: samples[name]["book"] for name in samples}
    monkeypatch.setattr(db, "dailyGet", lambda _prefix, _today, url, parse: parse(pages[url]))
    monkeypatch.setattr(db, "cachedGet", lambda _key, url, parse: parse(books[url]))
    answer = constituents.latest(None)
    assert {n: a["year"] for n, a in answer.items()} == {n: s["year"] for n, s in samples.items()}
    assert answer["students"]["schools"]["M015"]["01"] > 0 and answer["teachers"]["schools"]["M015"]["all"] > 0
    assert "K037" in answer["students"]["schools"] and "K037" not in answer["teachers"]["schools"]
