"""Command-line entry point: ``python -m stuck_report [options] [CSV | -]``."""

from __future__ import annotations

import argparse
import csv
import os
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from .dedupe import Application, build_applications
from .normalize import (
    DataIssue,
    InputError,
    load_records,
    manager_key,
    source_label,
    source_name,
    unify_manager_names,
)
from .render import DEFAULT_PAGE_SIZE, render_data_quality, render_report
from .report import (
    DATA_QUALITY_FILENAME,
    ManagerReport,
    build_reports,
    report_filename,
    summarize_unassigned,
)
from .rules import EvaluationContext, StuckResult, find_stuck

DEFAULT_OUT_DIR = "output"


# --------------------------------------------------------------------------
# Arguments
# --------------------------------------------------------------------------


def _iso_date(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected YYYY-MM-DD, got {text!r}") from None


def _non_negative(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a whole number, got {text!r}") from None
    if value < 0:
        raise argparse.ArgumentTypeError("must be 0 or more")
    return value


def parse_manager_list(text: str) -> list[str]:
    """Split a comma-separated list of names.

    Quotes work as in a CSV file, so a name containing a comma can be given as
    ``'"Varga, Leah",Owen Price'``. Names that are the same apart from case,
    spacing or punctuation are given only once.
    """
    names, seen = [], set()
    for name in next(csv.reader([text], skipinitialspace=True), []):
        name = " ".join(name.split())
        if name and manager_key(name) not in seen:
            seen.add(manager_key(name))
            names.append(name)
    if not names:
        raise argparse.ArgumentTypeError("give at least one hiring manager's name")
    return names


def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="python -m stuck_report",
        description="Build one HTML 'stuck candidates' report per hiring manager.",
    )
    p.add_argument("csv", nargs="?", default="applicants.csv", help="applicant CSV, or - to read standard input (default: %(default)s)")
    p.add_argument("--as-of", type=_iso_date, default=None,
                   help="treat this date (YYYY-MM-DD) as today (default: today's date)")
    p.add_argument("--hiring-managers", type=parse_manager_list, default=None, metavar="NAMES",
                   help='only these hiring managers, comma-separated, e.g. "Leah Varga","Owen Price" '
                        "(default: all)")
    p.add_argument("--out-dir", default=None,
                   help=f"where to write the reports (default: {DEFAULT_OUT_DIR})")
    p.add_argument("--stdout", action="store_true",
                   help="write the one selected report to standard output instead of files; "
                        "needs --hiring-managers with exactly one name")
    p.add_argument("--stale-days", type=_non_negative, default=7,
                   help="rule (c): stuck if the status is unchanged for MORE than this many days (default: %(default)s)")
    p.add_argument("--grace-days", type=_non_negative, default=1,
                   help="rules (a)/(b): stuck if waiting MORE than this many days (default: %(default)s)")
    p.add_argument("--page-size", type=_non_negative, default=DEFAULT_PAGE_SIZE,
                   help="rows per page in each table; 0 = no paging (default: %(default)s)")
    args = p.parse_args(argv)

    if args.stdout:
        if args.out_dir is not None:
            p.error("use either --stdout or --out-dir, not both")
        if args.hiring_managers is None or len(args.hiring_managers) != 1:
            p.error("--stdout writes a single report, so it needs --hiring-managers "
                    "with exactly one name")
    if args.out_dir is None:
        args.out_dir = DEFAULT_OUT_DIR
    return args


# --------------------------------------------------------------------------
# Pipeline
# --------------------------------------------------------------------------


class NoApplications(Exception):
    """The file was readable but held no usable applications."""


@dataclass
class Outcome:
    """Everything worked out from one CSV, before anything is written."""

    source: str        # for messages: the path, or "standard input"
    source_name: str   # shown on the pages: the file name, or "standard input"
    record_count: int
    apps: list[Application]
    issues: list[DataIssue]
    stuck: list[StuckResult]
    reports: list[ManagerReport]  # only the selected managers


def select_reports(reports: list[ManagerReport], wanted: list[str] | None,
                   source_name: str) -> list[ManagerReport]:
    """Keep the reports for ``wanted`` managers (all if ``None``).

    Names match ignoring case, spacing and punctuation. A name that isn't in the
    data is an error, so a typo can't silently mean a missing report.
    """
    if wanted is None:
        return reports
    by_key = {manager_key(r.manager): r for r in reports}
    unknown = [name for name in wanted if manager_key(name) not in by_key]
    if unknown:
        known = ", ".join(r.manager for r in reports) or "none"
        raise InputError(
            f"no hiring manager called {', '.join(repr(n) for n in unknown)} in "
            f"{source_name}. Hiring managers in the file: {known}."
        )
    keys = {manager_key(name) for name in wanted}
    return [r for r in reports if manager_key(r.manager) in keys]


def analyse(csv_path: str | Path, ctx: EvaluationContext,
            managers: list[str] | None = None) -> Outcome:
    """Read, clean, evaluate and select. Writes nothing.

    ``csv_path`` may be ``"-"`` for standard input. Raises ``InputError`` if the
    input can't be used or a requested manager isn't in it.
    """
    name = source_name(csv_path)
    records, issues = load_records(csv_path)
    records, name_issues = unify_manager_names(records)
    apps, dedupe_issues = build_applications(records)
    issues += name_issues + dedupe_issues
    stuck = find_stuck(apps, ctx)
    reports = build_reports(apps, issues, stuck, ctx, name) if apps else []
    if apps:
        reports = select_reports(reports, managers, name)
    return Outcome(source_label(csv_path), name, len(records), apps, issues, stuck, reports)


def _summary_lines(outcome: Outcome, ctx: EvaluationContext) -> list[str]:
    lines = [f"{outcome.record_count} usable rows -> {len(outcome.apps)} applications; "
             f"{len(outcome.stuck)} stuck as of {ctx.as_of.isoformat()}."]
    kinds = Counter(i.kind for i in outcome.issues)
    if kinds:
        lines.append("Data issues: " + ", ".join(f"{k} x{n}" for k, n in sorted(kinds.items())))
    return lines


def _report_line(report: ManagerReport, where: str) -> str:
    return (f"  {report.manager}: {len(report.results)} stuck ({report.own_count} assigned, "
            f"{report.unassigned_count} unassigned) -> {where}")


def _unique_filenames(names: list[str]) -> list[str]:
    """Report file names, made unique so one report can never overwrite another."""
    seen: dict[str, int] = {}
    out = []
    for manager in names:
        base = report_filename(manager)
        n = seen.get(base, 0) + 1
        seen[base] = n
        out.append(base if n == 1 else base.replace(".html", f"_{n}.html"))
    return out


def run(csv_path: str | Path, ctx: EvaluationContext, out_dir: str | Path,
        page_size: int = DEFAULT_PAGE_SIZE, managers: list[str] | None = None) -> list[Path]:
    """Write the selected managers' reports and the data-quality page to ``out_dir``.

    Returns the paths written. Raises ``InputError`` if the file can't be used,
    and ``NoApplications`` (after writing the data-quality page) if it holds no
    usable rows.
    """
    outcome = analyse(csv_path, ctx, managers)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    dq_path = out / DATA_QUALITY_FILENAME
    dq_path.write_text(render_data_quality(outcome.issues, summarize_unassigned(outcome.apps, outcome.stuck),
                                           outcome.source_name, ctx), encoding="utf-8")
    if not outcome.apps:
        raise NoApplications(
            f"{outcome.source}: no usable applications"
            + (f" ({len(outcome.issues)} problem(s) listed in {dq_path})." if outcome.issues else ".")
            + " No hiring manager reports were written."
        )

    written = []
    for report, name in zip(outcome.reports, _unique_filenames([r.manager for r in outcome.reports])):
        path = out / name
        path.write_text(render_report(report, page_size=page_size), encoding="utf-8")
        written.append(path)

    for line in _summary_lines(outcome, ctx):
        print(line)
    for report, path in zip(outcome.reports, written):
        print(_report_line(report, str(path)))
    print(f"  Office manager: data quality notes -> {dq_path}")
    return [*written, dq_path]


def run_to_stdout(csv_path: str | Path, ctx: EvaluationContext, manager: str,
                  page_size: int = DEFAULT_PAGE_SIZE) -> None:
    """Write one manager's report to standard output and the summary to stderr.

    Nothing else goes to stdout, so it can be piped straight into a parser.
    No files are written.
    """
    outcome = analyse(csv_path, ctx, [manager])
    if not outcome.apps:
        raise NoApplications(f"{outcome.source}: no usable applications. Nothing was written.")
    (report,) = outcome.reports
    html = render_report(report, page_size=page_size)

    stream = getattr(sys.stdout, "buffer", None)
    if stream is not None:  # a real stdout: always UTF-8, whatever the terminal's encoding
        stream.write(html.encode("utf-8"))
        stream.flush()
    else:  # e.g. a StringIO in tests
        sys.stdout.write(html)
        sys.stdout.flush()

    for line in _summary_lines(outcome, ctx):
        print(line, file=sys.stderr)
    print(_report_line(report, "standard output"), file=sys.stderr)


def main(argv=None) -> int:
    """Exit codes: 0 = reports written, 1 = no usable applications, 2 = can't run."""
    args = parse_args(argv)
    ctx = EvaluationContext(
        as_of=args.as_of or date.today(),
        stale_days=args.stale_days,
        grace_days=args.grace_days,
    )
    try:
        if args.stdout:
            run_to_stdout(args.csv, ctx, args.hiring_managers[0], args.page_size)
        else:
            run(args.csv, ctx, args.out_dir, args.page_size, args.hiring_managers)
    except InputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except NoApplications as exc:
        print(f"warning: {exc}", file=sys.stderr)
        return 1
    except BrokenPipeError:
        # The reader stopped early (e.g. `| head`). Point stdout at devnull so
        # Python doesn't complain again while shutting down.
        try:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        except (OSError, ValueError):
            pass
        return 1
    except OSError as exc:  # e.g. the output folder can't be written
        print(f"error: can't write to {args.out_dir}: {exc.strerror or exc}", file=sys.stderr)
        return 2
    return 0
