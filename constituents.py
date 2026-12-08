"""
Enrollment and teacher counts per school, from two NYC Public Schools InfoHub workbooks: the Demographic Snapshot (audited
October 31 register of every district and charter school, per grade, for the last five school years; the newest year is used)
and the yearly Local Law 226 report on school-based staff (school-wide counts of active teachers, district schools only:
charters aren't in it). Both are matched on location code (DBN without its prefix): the staff report files high schools under
their superintendency (71M475, not 02M475).
"""
import io
import re
import urllib.parse

import openpyxl

import classSize
import db

ENROLLMENT_PAGE = "https://infohub.nyced.org/reports/students-and-schools/school-quality/information-and-data-overview"
STAFF_PAGE = "https://infohub.nyced.org/reports/government-reports/report-on-school-based-staff-demographics"
ENROLLMENT_LINK = re.compile(r'href="([^"]*/demographic-snapshot-[\d-]+-to-\d{4}-(\d{2})-public\.xlsx)"')  # ...-2025-26-public
STAFF_LINK = re.compile(r'href="([^"]*/staff-demographics-fy(\d{2})[^"/]*\.xlsx)"')  # e.g. ...-fy25-v-redacted: fiscal 2025
GRADES = {"3K": "Grade 3K", "PK": "Grade PK (Half Day & Full Day)", "0K": "Grade K",  # grade code -> enrollment column
          **{f"{g:02d}": f"Grade {g}" for g in range(1, 13)}}
SOURCES = {"students": (ENROLLMENT_PAGE, ENROLLMENT_LINK, "School", GRADES, 1),  # count -> page, link, sheet, columns (key ->
           "teachers": (STAFF_PAGE, STAFF_LINK, "Gender", {"all": "Teachers"}, 2)}  # header), header row (staff report: row 2)


def newestLink(page, pageUrl, link):
    """
    The newest workbook linked from an InfoHub page, by the school year its file name ends in.
    :param page: str. the page's HTML
    :param pageUrl: str. the page's URL, to resolve relative links against
    :param link: re.Pattern. matches a workbook link: group 1 is its URL, group 2 the last two digits of its school year's end
    :return: dict with url and year (e.g. "2025-26", as the workbooks write it)
    """
    best = max(link.finditer(page), key=lambda m: m.group(2))
    return {"url": urllib.parse.urljoin(pageUrl, best.group(1)), "year": f"20{int(best.group(2)) - 1}-{best.group(2)}"}


def counts(content, sheet, columns, year, header=1):
    """
    Counts per school from a workbook sheet with a DBN column.
    :param content: bytes. the .xlsx file
    :param sheet: str. the sheet's name
    :param columns: dict. key (e.g. a grade code) -> header of the column counted under it
    :param year: str. school year (e.g. "2025-26") of the rows kept in a sheet with a Year column; other sheets keep every row
    :param header: int. the header row's number; rows under it without a DBN (sub-headers, blank rows) are skipped
    :return: dict. location code (DBN without its district) -> dict of key -> count
    """
    book = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    return {r["DBN"][2:]: {k: r[c] for k, c in columns.items()} for r in classSize.records(book[sheet], header)
            if r["DBN"] is not None and r.get("Year", year) == year}


def latest(today):
    """
    The newest enrollment and teacher counts. Each InfoHub page is re-read once a day; each workbook is downloaded and parsed
    once.
    :param today: datetime.date. the day the page copies are for
    :return: dict. "students" and "teachers" -> dict with year (e.g. "2025-26") and schools (location code -> dict of count
             per grade code, or of the school-wide count under "all": the staff report doesn't break teachers out by grade)
    """
    answer = {}
    for name, (page, link, sheet, columns, header) in SOURCES.items():
        report = db.dailyGet(f"{name}Page", today, page, parse=lambda content: newestLink(content.decode(), page, link))
        answer[name] = {"year": report["year"],
                        "schools": db.cachedGet(f"{name}:{report['url']}",
                                                report["url"],
                                                parse = lambda content: counts(content, sheet, columns, report["year"], header),
                                                ),
                        }
    return answer
