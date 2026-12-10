"""Load the applicant CSV and normalize each row into a ``Record``.

Everything messy about the source file is handled here, so later stages can
trust their inputs:

* statuses are mapped case-insensitively onto one canonical spelling;
* status dates in any of the known formats are parsed into ``datetime.date``;
* blank hiring managers become ``None`` (meaning "unassigned");
* anything that cannot be understood is reported as a ``DataIssue`` instead of
  being silently dropped or guessed at.
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

# --------------------------------------------------------------------------
# Pipeline definition
# --------------------------------------------------------------------------

NEW_CANDIDATE = "New Candidate"
SEND_ASSESSMENT = "Send Assessment"
ASSESSMENT_COMPLETED = "Assessment Completed"
INTERVIEW_REQUESTED = "Interview Requested"
INTERVIEW_SCHEDULED = "Interview Scheduled"
OFFER_SENT = "Offer Sent"
REJECTED = "Rejected"

#: The forward pipeline, in order. "Rejected" can follow any of these.
PIPELINE: tuple[str, ...] = (
    NEW_CANDIDATE,
    SEND_ASSESSMENT,
    ASSESSMENT_COMPLETED,
    INTERVIEW_REQUESTED,
    INTERVIEW_SCHEDULED,
    OFFER_SENT,
)

#: Statuses after which an application can never be stuck.
TERMINAL_STATUSES: frozenset[str] = frozenset({REJECTED})

#: Statuses that come before the assessment is finished. A score on one of
#: these rows is not trusted (the score column looks misaligned in the source).
PRE_ASSESSMENT_STATUSES: frozenset[str] = frozenset({NEW_CANDIDATE, SEND_ASSESSMENT})

_STATUS_LOOKUP = {s.casefold(): s for s in (*PIPELINE, REJECTED)}


def stage_index(status: str) -> int:
    """Position in the pipeline, for ordering. Rejected sorts after everything."""
    return PIPELINE.index(status) if status in PIPELINE else len(PIPELINE)


# --------------------------------------------------------------------------
# Field parsers
# --------------------------------------------------------------------------

#: Date formats seen in the source. Slash dates are US month-first
#: (e.g. "11/30/2026" can only be read that way).
DATE_FORMATS: tuple[str, ...] = ("%Y-%m-%d", "%d %b %Y", "%d %B %Y", "%m/%d/%Y")

_WS = re.compile(r"\s+")


def clean(text: str | None) -> str:
    """Trim and collapse internal whitespace."""
    return _WS.sub(" ", text or "").strip()


def normalize_status(raw: str | None) -> str | None:
    """Return the canonical status, or ``None`` if it is not recognized."""
    return _STATUS_LOOKUP.get(clean(raw).casefold())


def parse_date(raw: str | None) -> date | None:
    """Parse a status date in any known format. Blank or unknown -> ``None``."""
    text = clean(raw)
    if not text:
        return None
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def parse_score(raw: str | None) -> int | None:
    text = clean(raw)
    if not text:
        return None
    try:
        return int(float(text))
    except ValueError:
        return None


# --------------------------------------------------------------------------
# Data model
# --------------------------------------------------------------------------

#: An application is identified by (candidate name, email, job title).
AppKey = tuple[str, str, str]


def sort_name(name: str) -> tuple[str, str]:
    """(last name, first names) for sorting. The last word is taken as the last name.

    "Alba Gallo" -> ("gallo", "alba"); "Mary Ann de Vries" -> ("vries", "mary ann de").
    Multi-word surnames would need a separate last-name column in the source.
    """
    parts = clean(name).casefold().split(" ")
    return (parts[-1], " ".join(parts[:-1]))


def make_key(name: str, email: str, job_title: str) -> AppKey:
    return (name.casefold(), email.casefold(), job_title.casefold())


@dataclass(frozen=True)
class Record:
    """One normalized CSV row."""

    row_number: int  # line number in the CSV, header = line 1
    name: str
    email: str
    job_title: str
    hiring_manager: str | None  # None = unassigned
    status: str
    status_date: date | None
    score: int | None
    raw_date: str = ""

    @property
    def key(self) -> AppKey:
        return make_key(self.name, self.email, self.job_title)


@dataclass(frozen=True)
class DataIssue:
    """A data-quality problem, worth showing to the people who own the data.

    ``hiring_manager`` routes the issue to that manager's report. ``None`` means
    the application is unassigned, so the issue goes to every report.
    ``is_global`` issues (about the file as a whole) also go to every report.
    """

    kind: str
    message: str
    rows: tuple[int, ...] = ()
    hiring_manager: str | None = None
    is_global: bool = False


# --------------------------------------------------------------------------
# Loading
# --------------------------------------------------------------------------

#: Expected CSV headers, mapped to Record field names.
COLUMNS = {
    "Candidate Name": "name",
    "Email": "email",
    "Job Title": "job_title",
    "Hiring Manager": "hiring_manager",
    "Status": "status",
    "Status Date": "status_date",
    "Assessment Score": "score",
}


def load_records(path: str | Path) -> tuple[list[Record], list[DataIssue]]:
    """Read and normalize the CSV. Rows that cannot be used become issues."""
    records: list[Record] = []
    issues: list[DataIssue] = []

    with open(path, newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        missing = [c for c in COLUMNS if c not in (reader.fieldnames or [])]
        if missing:
            raise ValueError(f"{path}: missing expected column(s): {', '.join(missing)}")

        for line_no, row in enumerate(reader, start=2):
            name = clean(row["Candidate Name"])
            email = clean(row["Email"]).lower()
            job = clean(row["Job Title"])
            manager = clean(row["Hiring Manager"]) or None
            raw_status = clean(row["Status"])
            raw_date = clean(row["Status Date"])

            if not (name and email and job):
                issues.append(DataIssue(
                    "row-incomplete",
                    f"Row {line_no} is missing a name, email or job title, so it was skipped.",
                    (line_no,), manager,
                ))
                continue

            status = normalize_status(raw_status)
            if status is None:
                issues.append(DataIssue(
                    "status-unrecognized",
                    f"{name} ({job}): status {raw_status!r} is not a known pipeline "
                    f"status, so the row was skipped. Please correct it.",
                    (line_no,), manager,
                ))
                continue

            status_date = parse_date(raw_date)
            if raw_date and status_date is None:
                issues.append(DataIssue(
                    "date-unparseable",
                    f"{name} ({job}): status date {raw_date!r} is not in a recognized "
                    f"format, so it was treated as missing.",
                    (line_no,), manager,
                ))

            records.append(Record(
                row_number=line_no,
                name=name,
                email=email,
                job_title=job,
                hiring_manager=manager,
                status=status,
                status_date=status_date,
                score=parse_score(row["Assessment Score"]),
                raw_date=raw_date,
            ))

    return records, issues
