"""
School-bus eligibility rules of NYC Public Schools: the table on their eligibility page, re-read on demand and turned
into machine-readable rules by Claude whenever its text changes. Every version is kept in the eligibility table of
DataFiles/schools.db, so the last parsed rules survive an unreadable page, an API failure or missing credentials.
"""
import datetime
import hashlib
import html
import json
import logging
import re

import anthropic
import requests

import db

URL = "https://www.schools.nyc.gov/school-life/transportation/bus-eligibility"
MODEL = "claude-opus-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"  # lets the API retry a declined request on another model
SERVICES = {"none": "Not eligible", "omny": "OMNY card only", "busOrOmny": "School bus or OMNY card"}  # rule -> wording
SCHEMA = {"type": "object",  # Claude's reply: one rule per cell of the table
          "properties": {"rules": {"type": "array",
                                   "items": {"type": "object",
                                             "properties": {"grades": {"type": "array", "items": {"type": "integer"}},
                                                            "minMiles": {"type": "number"},
                                                            "service": {"type": "string", "enum": list(SERVICES)}},
                                             "required": ["grades", "minMiles", "service"],
                                             "additionalProperties": False}}},
          "required": ["rules"],
          "additionalProperties": False}
PROMPT = """Below is NYC Public Schools' school-bus eligibility table as plain text: one table row per line, cells \
separated by " | ". Rows are grade levels; columns are ranges of the walking distance from home to school.

Return one rule per cell below the header (each grade row × each distance column):
- grades: every grade the row covers, as integers, kindergarten = 0 (e.g. "Grades 3-6" -> [3, 4, 5, 6])
- minMiles: the column's lower distance bound in miles (0 when the column has no lower bound, e.g. "Less than 0.5 mile")
- service: "none" when not eligible, "omny" when only an OMNY card is offered, "busOrOmny" when a school bus or an \
OMNY card is offered

Use only what the table says.

Table:
"""


def tableText(page):
    """Plain text of the page's first table: one line per row, cells joined by " | "; "" if the page has no table."""
    table = re.search(r"<table.*?</table>", page, re.S | re.I)
    if table is None:
        return ""
    return "\n".join(" | ".join(" ".join(html.unescape(re.sub(r"<[^>]+>", " ", cell)).split())  # tags out, spaces collapsed
                                for cell in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", row, re.S | re.I))
                     for row in re.findall(r"<tr.*?</tr>", table.group(), re.S | re.I))


def parseTable(text):
    """
    Have Claude turn the table's text into rules, in the shape SCHEMA guarantees.
    :param text: str. the table, as from tableText
    :return: list of dict (grades, minMiles, service), or None when Claude declines or stops early
    """
    response = anthropic.Anthropic().beta.messages.create(model = MODEL,
                                                          max_tokens = 16000,
                                                          betas = [FALLBACK_BETA],
                                                          fallbacks = "default",  # the API picks the fallback model
                                                          output_config = {"effort": "high",
                                                                           "format": {"type": "json_schema", "schema": SCHEMA}},
                                                          messages = [{"role": "user", "content": f"{PROMPT}{text}"}],
                                                          )
    if response.stop_reason != "end_turn":  # refusal (by every model tried) or max_tokens
        logging.warning(f"Eligibility table not parsed: {response.stop_reason = }")
        return None
    return json.loads(next(b.text for b in response.content if b.type == "text"))["rules"]


def latest():
    """The most recently stored parsed rules, or None if no version was ever parsed."""
    rows = db.execute("SELECT parsed FROM eligibility WHERE parsed IS NOT NULL ORDER BY storedAt DESC LIMIT 1")
    return json.loads(rows[0][0]) if rows else None


def refresh():
    """
    Re-read the eligibility page and, when its table's text is new (or was never parsed), have Claude parse it and store
    the text with its rules.
    :return: list of dict. the rules of the current table, else the last parsed ones; None if no version was ever parsed
    """
    try:
        response = requests.get(URL, headers=db.HEADERS, timeout=db.TIMEOUT)
        response.raise_for_status()
    except requests.RequestException as e:
        logging.warning(f"Eligibility page not read: {e = }")
        return latest()
    text = tableText(response.text)
    if not text:
        logging.warning("Eligibility page has no table")
        return latest()
    digest = hashlib.sha256(text.encode()).hexdigest()
    known = db.execute("SELECT parsed FROM eligibility WHERE hash = ?", (digest,))
    if known and known[0][0] is not None:
        return json.loads(known[0][0])  # unchanged table, already parsed
    try:
        rules = parseTable(text)
    except (anthropic.AnthropicError, TypeError) as e:  # API or network error; TypeError: no credentials configured
        logging.warning(f"Eligibility table not parsed: {e = }")
        rules = None
    db.execute("INSERT OR REPLACE INTO eligibility VALUES (?, ?, ?, ?)",
               (digest, text, json.dumps(rules) if rules is not None else None, datetime.datetime.now().isoformat()))
    return rules if rules is not None else latest()


def service(rules, grade, miles):
    """The service (a key of SERVICES) for a grade (0 = K) at a distance in miles; None if no rule covers the grade."""
    covering = [r for r in rules if grade in r["grades"] and r["minMiles"] <= miles]
    return max(covering, key=lambda r: r["minMiles"])["service"] if covering else None
