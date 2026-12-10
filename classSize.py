"""
Average class sizes from the NYC Public Schools class size reports on InfoHub (published each November, February and
June): the newest school-level workbook, by school, program and grade (K-5) or grade band (MS = 6-8, HS = 9-12, the finest
split the report gives). Only district schools are reported: charter and District 75 schools are not in it.
"""
import io
import re
import urllib.parse

import openpyxl

import db

PAGE = "https://infohub.nyced.org/reports/government-reports/class-size-reports"
LINK = re.compile(r'href="([^"]*/([a-z]+)-(\d{4})-(\d{2})-class-size---school\.xlsx)"')  # report kind (month) and school year
CORE = {"English", "Math", "Science", "Social Studies"}  # MS/HS departments counted: the core subjects
BANDS = {"MS": {"06", "07", "08"}, "HS": {"09", "10", "11", "12"}}  # MS/HS grade band -> the grade codes it spans
COMBINED = "K-8 SC"  # grade level of the K-8 special (self-contained) classes, which are only reported for all grades together
COMBINED_GRADES = {"0K", "01", "02", "03", "04", "05", "06", "07", "08"}  # the grades COMBINED rows cover
PROGRAMS = {"Gen Ed": "General education: one teacher",  # report program -> what it means (SC ratios: see describe)
            "ICT": "Integrated Co-Teaching: students with and without IEPs (special-education plans) learn together, taught by "
                   "a general-education teacher and a special-education teacher",
            "G&T": "Gifted & Talented",
            "ICT & G&T": "Gifted & Talented class taught by Integrated Co-Teaching (two teachers; students with and without "
                         "IEPs)",
            "Accelerated": "Accelerated (advanced) class",
            "ICT & Acc": "Accelerated class taught by Integrated Co-Teaching (two teachers; students with and without IEPs)",
            "SC": "Special class (self-contained): only students with IEPs, in a small class with a special-education teacher"}
SC_RATIO = re.compile(r"SC (\d+):(\d+)(?::(\d+))?")  # e.g. SC 12:1:1 = at most 12 students, 1 teacher, 1 paraprofessional


def newestReport(page):
    """
    The newest school-level workbook linked from the class size reports page: the latest school year, and within it the
    first one listed (the page lists reports newest first).
    :param page: str. the page's HTML
    :return: dict with url and label (e.g. "November 2026–27")
    """
    best = max(enumerate(LINK.finditer(page)), key=lambda p: (p[1].group(3), -p[0]))[1]
    return {"url": urllib.parse.urljoin(PAGE, best.group(1)), "label": f"{best.group(2).title()} {best.group(3)}–{best.group(4)}"}


def describe(program):
    """What a report program means, e.g. for a hover tooltip; "" for a program not known here."""
    ratio = SC_RATIO.fullmatch(program)
    if ratio is None:
        return PROGRAMS.get(program, "")
    students, teachers, aides = ratio.group(1), ratio.group(2), ratio.group(3) if ratio.group(3) is not None else "0"
    return (f"{PROGRAMS['SC']}. {program[3:]}: at most {students} students, {teachers} teacher{'s' if teachers != '1' else ''}"
            f" and {aides} paraprofessional{'s' if aides != '1' else ''}")


def records(sheet, header=1):
    """The rows of a worksheet under its header row (row number header) as dicts keyed by that row's column names."""
    rows = sheet.iter_rows(min_row=header, values_only=True)
    header = next(rows)
    return (dict(zip(header, r)) for r in rows)


def parseWorkbook(content):
    """
    Reduce a school-level class size workbook to the classes counted here: K-5 official (homeroom) classes of a single
    grade (bridge classes span several grades, and specials are 'Cluster' rows), the K-8 special-class homerooms (only
    reported for K-8 combined, so they keep the COMBINED grade level and match no single grade) and MS/HS core-subject
    classes, leaving out AIS (academic intervention) pull-out groups. A grade-6 homeroom is kept only at schools without
    MS rows, since MS core-subject rows already count those students.
    :param content: bytes. the .xlsx file
    :return: dict. location code (DBN without its district) -> list of [grade code (0K-06), band (MS, HS) or COMBINED,
             program, students, classes]
    """
    book = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    rows = [(r["DBN"], "0K" if r["Grade Level"] == "K" else r["Grade Level"], r["Program Type"], r["Number of Students"],
             r["Number of Classes"])
            for r in records(book["K-5 Average"])
            if r["Subject"] == "Official Class" and (r["Grade Level"] in ("K", COMBINED) or r["Grade Level"].isdigit())]
    rows += [(r["DBN"], r["Grade Band"], r["Program Type"], r["Number of Students"], r["Number of Classes"])
             for r in records(book["MS HS Average"]) if r["Department"] in CORE and not r["Subject"].endswith("AIS")]
    middle = {dbn for dbn, grade, *_rest in rows if grade == "MS"}
    answer = {}
    for dbn, *row in rows:
        if row[0] == "06" and dbn in middle:
            continue
        answer.setdefault(dbn[2:], []).append(row)
    return answer


def averages(rows, codes):
    """
    Average class size per program over a school's classes in the given grades: total students over total classes of the
    matching rows, so every class weighs the same. An MS or HS row matches any grade of its band; a COMBINED
    row matches only COMBINED itself.
    :param rows: list of [grade code or band, program, students, classes]. one school's rows, from parseWorkbook
    :param codes: set of str. grade codes (0K, 01, ...)
    :return: list of (program, average, classes), most classes first; empty when no row matches
    """
    totals = {}  # program -> [students, classes]
    for grade, program, students, classes in rows:
        if not codes & BANDS.get(grade, {grade}):
            continue
        total = totals.setdefault(program, [0, 0])
        total[0], total[1] = total[0] + students, total[1] + classes
    return sorted(((p, s / c, c) for p, (s, c) in totals.items()), key=lambda t: -t[2])


def generalAverage(rows, codes):
    """
    Average class size over a school's classes in the given grades (as averages), every class weighing the same, leaving
    out the special (SC) classes, which are capped small by law and would make a school's other classes look smaller.
    :param rows: list of [grade code or band, program, students, classes]. one school's rows, from parseWorkbook
    :param codes: set of str. grade codes (0K, 01, ...)
    :return: float, or None when no class but special ones matches
    """
    found = [(a, c) for p, a, c in averages(rows, codes) if not p.startswith("SC")]
    return sum(a * c for a, c in found) / sum(c for _a, c in found) if found else None


def latest(today):
    """
    The newest school-level class size report. The reports page is re-read once a day; each workbook is downloaded and
    parsed once.
    :param today: datetime.date. the day the page copy is for
    :return: dict with label (str) and schools (dict, see parseWorkbook)
    """
    report = db.dailyGet("classSizePage", today, PAGE, parse=lambda content: newestReport(content.decode()))
    return {"label": report["label"], "schools": db.cachedGet(f"classSize:{report['url']}", report["url"], parse=parseWorkbook)}
