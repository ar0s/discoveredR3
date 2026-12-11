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
import io
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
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
    """Parse a score like "85" or "85.0". Blank, non-numeric, NaN or infinite -> ``None``."""
    text = clean(raw)
    if not text:
        return None
    try:
        value = float(text)
    except ValueError:
        return None
    if value != value or value in (float("inf"), float("-inf")):  # NaN or infinite
        return None
    return int(value)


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


class InputError(Exception):
    """The input file can't be used at all (missing, empty, wrong columns...).

    The message is written for the person running the program, not a developer.
    """


#: Expected CSV headers, mapped to Record field names. Headers in the file are
#: matched ignoring case and extra spaces.
COLUMNS = {
    "Candidate Name": "name",
    "Email": "email",
    "Job Title": "job_title",
    "Hiring Manager": "hiring_manager",
    "Status": "status",
    "Status Date": "status_date",
    "Assessment Score": "score",
}


def _header_key(text: str | None) -> str:
    return clean(text).casefold()


#: Give this as the CSV path to read standard input instead of a file.
STDIN = "-"


def is_stdin(path: str | Path) -> bool:
    """True only for the string ``"-"``. A file really called ``-`` can be given as ``./-``."""
    return isinstance(path, str) and path == STDIN


def source_label(path: str | Path) -> str:
    """How messages refer to the input: its path, or "standard input"."""
    return "standard input" if is_stdin(path) else str(path)


def source_name(path: str | Path) -> str:
    """The short name shown on the pages: the file name, or "standard input"."""
    return "standard input" if is_stdin(path) else Path(path).name


def _read_bytes(path: str | Path) -> bytes:
    if is_stdin(path):
        stream = sys.stdin
        if stream is None:
            raise InputError("standard input isn't available.")
        try:
            buffer = getattr(stream, "buffer", None)  # raw bytes, so the encoding check below works
            return buffer.read() if buffer is not None else stream.read().encode("utf-8")
        except (OSError, ValueError) as exc:  # ValueError: stdin was closed
            raise InputError(f"standard input can't be read ({getattr(exc, 'strerror', None) or exc}).") from None
    path = Path(path)
    try:
        return path.read_bytes()
    except FileNotFoundError:
        raise InputError(f"{path}: file not found.") from None
    except IsADirectoryError:
        raise InputError(f"{path}: is a folder, not a CSV file.") from None
    except OSError as exc:
        raise InputError(f"{path}: can't be read ({exc.strerror or exc}).") from None


def _read_text(path: str | Path) -> tuple[str, DataIssue | None]:
    """Read the input as UTF-8, falling back to Windows-1252 (common for Excel exports)."""
    data = _read_bytes(path)
    try:
        return data.decode("utf-8-sig"), None
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace"), DataIssue(
            "encoding",
            f"{source_name(path)} is not UTF-8, so it was read as Windows-1252 (Excel's usual "
            f"encoding). Check accented names; if any look wrong, re-save the file as "
            f"\"CSV UTF-8\".",
            is_global=True,
        )


def load_records(path: str | Path) -> tuple[list[Record], list[DataIssue]]:
    """Read and normalize the CSV. Rows that cannot be used become issues.

    ``path`` may be ``"-"`` to read standard input. Raises ``InputError`` if the
    input as a whole can't be used.
    """
    label = source_label(path)
    text, encoding_issue = _read_text(path)
    records: list[Record] = []
    issues: list[DataIssue] = [encoding_issue] if encoding_issue else []

    if not text.strip():
        raise InputError(f"{label} is empty.")

    reader = csv.reader(io.StringIO(text, newline=""))
    prev_end = 0  # last line of the previous record
    try:
        header = next((row for row in reader if any(cell.strip() for cell in row)), None)
        if header is None:
            raise InputError(f"{label} has no header row.")
        positions = {_header_key(h): i for i, h in reversed(list(enumerate(header)))}
        missing = [c for c in COLUMNS if _header_key(c) not in positions]
        if missing:
            found = ", ".join(repr(clean(h)) for h in header if clean(h)) or "none"
            raise InputError(
                f"{label} is missing column(s) {', '.join(missing)}. "
                f"Columns found: {found}."
            )
        index = {field: positions[_header_key(col)] for col, field in COLUMNS.items()}
        width = len(header)

        prev_end = reader.line_num
        for row in reader:
            line_no, end_line = prev_end + 1, reader.line_num  # a quoted value can span lines
            prev_end = end_line
            if not any(cell.strip() for cell in row):
                continue  # blank line
            records_or_issue = _parse_row(row, index, width, line_no, end_line)
            for item in records_or_issue:
                (records if isinstance(item, Record) else issues).append(item)
    except csv.Error as exc:
        raise InputError(
            f"{label} isn't valid CSV ({exc}). This is usually an unmatched "
            f"quote mark; check line {prev_end + 1}."
        ) from None

    return records, issues


def _parse_row(row: list[str], index: dict[str, int], width: int,
               line_no: int, end_line: int) -> list[Record | DataIssue]:
    out: list[Record | DataIssue] = []

    def get(field: str) -> str:
        i = index[field]
        return row[i] if i < len(row) else ""

    name = clean(get("name"))
    email = clean(get("email")).lower()
    job = clean(get("job_title"))
    manager = clean(get("hiring_manager")) or None
    raw_status = clean(get("status"))
    raw_date = clean(get("status_date"))
    raw_score = clean(get("score"))
    who = f"{name} ({job})" if name and job else f"Line {line_no}"

    if any("\n" in cell or "\r" in cell for cell in row):
        out.append(DataIssue(
            "row-malformed",
            f"Lines {line_no}-{end_line} were read as one row because a value contains a "
            f"line break. This usually means an unmatched quote mark, which merges "
            f"rows together. Please check line {line_no}.",
            (line_no,), manager,
        ))
    elif len(row) != width:
        out.append(DataIssue(
            "row-malformed",
            f"{who}: line {line_no} has {len(row)} values but the header has {width}. "
            + ("The missing values were treated as blank." if len(row) < width
               else "The extra values were ignored."),
            (line_no,), manager,
        ))

    if not (name and email and job):
        out.append(DataIssue(
            "row-incomplete",
            f"Line {line_no} is missing a name, email or job title, so it was skipped.",
            (line_no,), manager,
        ))
        return out

    status = normalize_status(raw_status)
    if status is None:
        problem = "has no status" if not raw_status else (
            f"has status {raw_status[:60]!r}, which is not a known pipeline status")
        out.append(DataIssue(
            "status-unrecognized",
            f"{who}: line {line_no} {problem}, so the row was skipped. Please correct it.",
            (line_no,), manager,
        ))
        return out

    status_date = parse_date(raw_date)
    if raw_date and status_date is None:
        out.append(DataIssue(
            "date-unparseable",
            f"{who}: status date {raw_date!r} is not in a recognized format, so it was "
            f"treated as missing.",
            (line_no,), manager,
        ))

    score = parse_score(raw_score)
    if raw_score and score is None:
        out.append(DataIssue(
            "score-unparseable",
            f"{who}: assessment score {raw_score!r} is not a number, so it was ignored.",
            (line_no,), manager,
        ))

    out.append(Record(
        row_number=line_no,
        name=name,
        email=email,
        job_title=job,
        hiring_manager=manager,
        status=status,
        status_date=status_date,
        score=score,
        raw_date=raw_date,
    ))
    return out


# --------------------------------------------------------------------------
# Hiring manager names
# --------------------------------------------------------------------------


def manager_key(name: str) -> str:
    """Names that differ only in case, spacing or punctuation compare equal."""
    return re.sub(r"[^0-9a-z]+", "", name.casefold()) or name.casefold()


def unify_manager_names(records: list[Record]) -> tuple[list[Record], list[DataIssue]]:
    """Treat "Leah Varga", "leah varga" and "Leah-Varga" as one manager (the most common spelling).

    Without this, each spelling would get its own report, and those reports would
    share a file name, so one would overwrite the other.
    """
    spellings: dict[str, Counter] = defaultdict(Counter)
    for rec in records:
        if rec.hiring_manager:
            spellings[manager_key(rec.hiring_manager)][rec.hiring_manager] += 1

    canonical: dict[str, str] = {}
    issues: list[DataIssue] = []
    for counts in spellings.values():
        # Most common spelling wins; ties go to the alphabetically first.
        best = min(counts, key=lambda s: (-counts[s], s))
        for spelling in counts:
            canonical[spelling] = best
        if len(counts) > 1:
            variants = ", ".join(f"\"{s}\" ({n})" for s, n in counts.most_common())
            issues.append(DataIssue(
                "manager-spelling",
                f"The hiring manager is written in different ways: {variants}. They were "
                f"treated as one person, \"{best}\". Please make the spelling consistent.",
                hiring_manager=best,
            ))

    unified = [
        replace(rec, hiring_manager=canonical[rec.hiring_manager])
        if rec.hiring_manager and canonical[rec.hiring_manager] != rec.hiring_manager
        else rec
        for rec in records
    ]
    return unified, issues
