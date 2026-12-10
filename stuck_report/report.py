"""Decide what goes into each hiring manager's report.

Each manager gets:

* their own stuck applications, plus every **unassigned** stuck application
  (unassigned rows are deliberately repeated in every report);
* a summary of unassigned applications, so the gap gets fixed upstream.

Data issues go to a separate page for the office manager, who owns the data.
``ManagerReport.issues`` still holds the ones that touch this manager, in case
a later version wants to show them.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

from .dedupe import Application
from .normalize import DataIssue
from .rules import RULES, EvaluationContext, StuckResult, StuckRule

#: Report title used when the data names no hiring managers at all.
UNASSIGNED_ONLY = "Unassigned applications"


@dataclass
class UnassignedSummary:
    #: Jobs where *every* application lacks a hiring manager -> (job, count)
    fully_unassigned_jobs: list[tuple[str, int]] = field(default_factory=list)
    #: Unassigned applications in jobs that otherwise do have a manager
    other_unassigned: int = 0
    total_unassigned: int = 0
    stuck_unassigned: int = 0


@dataclass
class ManagerReport:
    manager: str
    results: list[StuckResult]
    issues: list[DataIssue]
    unassigned: UnassignedSummary
    ctx: EvaluationContext
    rules: list[StuckRule]
    source_name: str

    @property
    def own_results(self) -> list[StuckResult]:
        return [r for r in self.results if not r.app.is_unassigned]

    @property
    def unassigned_results(self) -> list[StuckResult]:
        return [r for r in self.results if r.app.is_unassigned]

    @property
    def own_count(self) -> int:
        return len(self.own_results)

    @property
    def unassigned_count(self) -> int:
        return len(self.unassigned_results)


def summarize_unassigned(apps: list[Application], stuck: list[StuckResult]) -> UnassignedSummary:
    per_job_total = Counter(a.job_title for a in apps)
    per_job_unassigned = Counter(a.job_title for a in apps if a.is_unassigned)
    fully = sorted(
        (job, n) for job, n in per_job_unassigned.items() if n == per_job_total[job]
    )
    fully_jobs = {job for job, _ in fully}
    return UnassignedSummary(
        fully_unassigned_jobs=fully,
        other_unassigned=sum(n for job, n in per_job_unassigned.items() if job not in fully_jobs),
        total_unassigned=sum(per_job_unassigned.values()),
        stuck_unassigned=sum(1 for r in stuck if r.app.is_unassigned),
    )


def build_reports(
    apps: list[Application],
    issues: list[DataIssue],
    stuck: list[StuckResult],
    ctx: EvaluationContext,
    source_name: str,
    rules: list[StuckRule] | None = None,
) -> list[ManagerReport]:
    rules = list(RULES if rules is None else rules)  # key order: a, b, c, d
    unassigned = summarize_unassigned(apps, stuck)
    managers = sorted({a.hiring_manager for a in apps if a.hiring_manager})
    if not managers:
        managers = [UNASSIGNED_ONLY]

    reports = []
    for manager in managers:
        def mine(owner: str | None) -> bool:
            return owner is None or owner == manager

        reports.append(ManagerReport(
            manager=manager,
            results=[r for r in stuck if mine(r.app.hiring_manager)],
            issues=[i for i in issues if i.is_global or mine(i.hiring_manager)],
            unassigned=unassigned,
            ctx=ctx,
            rules=rules,
            source_name=source_name,
        ))
    return reports


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.casefold()).strip("_") or "report"


def report_filename(manager: str) -> str:
    return f"stuck_candidates_{slugify(manager)}.html"


DATA_QUALITY_FILENAME = "data_quality_notes.html"
