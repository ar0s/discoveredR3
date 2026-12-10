"""Collapse normalized rows into one ``Application`` per (name, email, job).

Rules, applied to each group of rows that share a key:

1. **Exact duplicates** (same status, date, manager and score) are removed.
2. **Out-of-order "New Candidate" rows** are dropped as bad data. A New
   Candidate row is only valid as the first row chronologically, or right after
   a Rejected row (a re-application).
3. Of the rows that remain, the **chronologically latest** one is the current
   status. Ties go to the more advanced pipeline stage. If some rows have no
   date, the choice cannot be verified, so it is flagged.
4. A missing hiring manager is filled in from another row of the same
   application, if one has a manager.

Then, for the current status:

* a score on a pre-assessment status is kept but flagged: either the status is
  out of date or the score is wrong. Rule (d) shows it to the hiring manager.
* missing dates and missing scores are flagged.

Every decision that changes or discards data is recorded as a ``DataIssue``.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date

from .normalize import (
    NEW_CANDIDATE,
    PRE_ASSESSMENT_STATUSES,
    REJECTED,
    AppKey,
    DataIssue,
    Record,
    stage_index,
)


@dataclass
class Application:
    """The current state of one candidate's application for one job."""

    key: AppKey
    name: str
    email: str
    job_title: str
    hiring_manager: str | None
    status: str
    status_date: date | None
    score: int | None
    source_rows: tuple[int, ...]  # every CSV row that described this application
    current_row: int  # the CSV row the current status came from
    flags: list[str] = field(default_factory=list)  # short notes shown in the report

    @property
    def is_unassigned(self) -> bool:
        return self.hiring_manager is None


def _chrono_key(rec: Record) -> tuple:
    return (rec.status_date or date.min, stage_index(rec.status), rec.row_number)


def _label(rec: Record) -> str:
    return f"{rec.name} ({rec.job_title})"


def _when(rec: Record) -> str:
    return rec.status_date.isoformat() if rec.status_date else "no date"


def build_applications(records: list[Record]) -> tuple[list[Application], list[DataIssue]]:
    groups: dict[AppKey, list[Record]] = defaultdict(list)
    for rec in records:
        groups[rec.key].append(rec)

    apps: list[Application] = []
    issues: list[DataIssue] = []
    for group in groups.values():
        app, group_issues = _resolve_group(group)
        apps.append(app)
        issues.extend(group_issues)

    apps.sort(key=lambda a: a.current_row)
    return apps, issues


def _resolve_group(group: list[Record]) -> tuple[Application, list[DataIssue]]:
    issues: list[DataIssue] = []
    managers = {r.hiring_manager for r in group if r.hiring_manager}
    route = next(iter(managers)) if len(managers) == 1 else None

    # 1. Exact duplicates ---------------------------------------------------
    unique: list[Record] = []
    seen: dict[tuple, Record] = {}
    for rec in group:
        sig = (rec.status, rec.status_date, rec.hiring_manager, rec.score)
        if sig in seen:
            issues.append(DataIssue(
                "duplicate-removed",
                f"{_label(rec)}: row {rec.row_number} is an exact copy of row "
                f"{seen[sig].row_number} and was removed.",
                (seen[sig].row_number, rec.row_number), route,
            ))
        else:
            seen[sig] = rec
            unique.append(rec)

    # 2. Out-of-order "New Candidate" rows ----------------------------------
    kept = unique
    if len(unique) > 1:
        dated = sorted((r for r in unique if r.status_date), key=_chrono_key)
        undated = [r for r in unique if not r.status_date]
        kept = list(undated)
        prev: Record | None = None
        for rec in dated:
            if rec.status == NEW_CANDIDATE and prev is not None and prev.status != REJECTED:
                issues.append(DataIssue(
                    "invalid-transition-dropped",
                    f"{_label(rec)}: row {rec.row_number} says \"New Candidate\" on "
                    f"{_when(rec)}, after \"{prev.status}\" on {_when(prev)} (row "
                    f"{prev.row_number}). New Candidate can only be the first status or "
                    f"follow a rejection, so this row was dropped as bad data.",
                    (prev.row_number, rec.row_number), route,
                ))
                continue
            kept.append(rec)
            prev = rec

    # 3. Pick the current row -------------------------------------------------
    current = max(kept, key=_chrono_key)
    if len(kept) > 1:
        others = sorted((r for r in kept if r is not current), key=_chrono_key)
        if any(r.status_date is None for r in kept):
            issues.append(DataIssue(
                "conflict-unverified",
                f"{_label(current)}: rows {', '.join(str(r.row_number) for r in kept)} "
                f"disagree, and not all of them have a date. Row {current.row_number} "
                f"(\"{current.status}\") was used. Please confirm.",
                tuple(r.row_number for r in kept), route,
            ))
        else:
            history = " -> ".join(f"\"{r.status}\" ({_when(r)})" for r in (*others, current))
            issues.append(DataIssue(
                "history-collapsed",
                f"{_label(current)}: several rows describe this application ({history}). "
                f"The latest, row {current.row_number}, is used as the current status.",
                tuple(r.row_number for r in kept), route,
            ))

    # 4. Hiring manager -------------------------------------------------------
    manager = current.hiring_manager
    if len(managers) > 1:
        issues.append(DataIssue(
            "manager-conflict",
            f"{_label(current)}: rows name different hiring managers "
            f"({', '.join(sorted(managers))}). Row {current.row_number}'s manager "
            f"({manager or 'none'}) was used.",
            tuple(r.row_number for r in group), manager,
        ))
    if manager is None and managers:
        manager = sorted(managers)[0]
        issues.append(DataIssue(
            "manager-filled",
            f"{_label(current)}: the current row has no hiring manager, but another row "
            f"for this application names {manager}, so that was used.",
            tuple(r.row_number for r in group), manager,
        ))

    app = Application(
        key=current.key,
        name=current.name,
        email=current.email,
        job_title=current.job_title,
        hiring_manager=manager,
        status=current.status,
        status_date=current.status_date,
        score=current.score,
        source_rows=tuple(sorted(r.row_number for r in group)),
        current_row=current.row_number,
    )

    # Checks on the current status -------------------------------------------
    if app.status in PRE_ASSESSMENT_STATUSES and app.score is not None:
        issues.append(DataIssue(
            "score-before-assessment",
            f"{_label(current)}: has a score ({app.score}) but the status is "
            f"\"{app.status}\". Either the status is out of date or the score is wrong.",
            (current.row_number,), manager,
        ))

    if app.status_date is None:
        app.flags.append("Status date missing. Please verify.")
        issues.append(DataIssue(
            "date-missing",
            f"{_label(current)}: no status date for \"{app.status}\" (row "
            f"{current.row_number}), so days stuck is unknown.",
            (current.row_number,), manager,
        ))

    if (
        app.status not in PRE_ASSESSMENT_STATUSES
        and app.status != REJECTED
        and app.score is None
    ):
        issues.append(DataIssue(
            "score-missing",
            f"{_label(current)}: status is \"{app.status}\" but there is no assessment score.",
            (current.row_number,), manager,
        ))

    return app, issues
