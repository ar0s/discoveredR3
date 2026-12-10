"""Command-line entry point: ``python -m stuck_report [options] [CSV]``."""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from datetime import date
from pathlib import Path

from .dedupe import build_applications
from .normalize import InputError, load_records, unify_manager_names
from .render import DEFAULT_PAGE_SIZE, render_data_quality, render_report
from .report import DATA_QUALITY_FILENAME, build_reports, report_filename, summarize_unassigned
from .rules import EvaluationContext, find_stuck


def _iso_date(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected YYYY-MM-DD, got {text!r}") from None


def _non_negative(text: str) -> int:
    value = int(text)
    if value < 0:
        raise argparse.ArgumentTypeError("must be 0 or more")
    return value


def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="python -m stuck_report",
        description="Build one HTML 'stuck candidates' report per hiring manager.",
    )
    p.add_argument("csv", nargs="?", default="applicants.csv", help="applicant CSV (default: %(default)s)")
    p.add_argument("--as-of", type=_iso_date, default=None,
                   help="treat this date (YYYY-MM-DD) as today (default: today's date)")
    p.add_argument("--out-dir", default="output", help="where to write the reports (default: %(default)s)")
    p.add_argument("--stale-days", type=_non_negative, default=7,
                   help="rule (c): stuck if the status is unchanged for MORE than this many days (default: %(default)s)")
    p.add_argument("--page-size", type=_non_negative, default=DEFAULT_PAGE_SIZE,
                   help="rows per page in each table; 0 = no paging (default: %(default)s)")
    p.add_argument("--grace-days", type=_non_negative, default=1,
                   help="rules (a)/(b): stuck if waiting MORE than this many days (default: %(default)s)")
    return p.parse_args(argv)


class NoApplications(Exception):
    """The file was readable but held no usable applications."""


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
        page_size: int = DEFAULT_PAGE_SIZE) -> list[Path]:
    """Run the whole pipeline. Returns the paths of the files written.

    Raises ``InputError`` if the file can't be used, and ``NoApplications`` (after
    writing the data-quality page) if it holds no usable rows.
    """
    csv_path = Path(csv_path)
    records, issues = load_records(csv_path)
    records, name_issues = unify_manager_names(records)
    apps, dedupe_issues = build_applications(records)
    issues += name_issues + dedupe_issues
    stuck = find_stuck(apps, ctx)

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    dq_path = out / DATA_QUALITY_FILENAME
    dq_path.write_text(render_data_quality(issues, summarize_unassigned(apps, stuck),
                                           csv_path.name, ctx), encoding="utf-8")
    if not apps:
        raise NoApplications(
            f"{csv_path}: no usable applications"
            + (f" ({len(issues)} problem(s) listed in {dq_path})." if issues else ".")
            + " No hiring manager reports were written."
        )

    reports = build_reports(apps, issues, stuck, ctx, csv_path.name)
    written = []
    for report, name in zip(reports, _unique_filenames([r.manager for r in reports])):
        path = out / name
        path.write_text(render_report(report, page_size=page_size), encoding="utf-8")
        written.append(path)
    written.append(dq_path)

    print(f"{len(records)} usable rows -> {len(apps)} applications; "
          f"{len(stuck)} stuck as of {ctx.as_of.isoformat()}.")
    kinds = Counter(i.kind for i in issues)
    if kinds:
        print("Data issues: " + ", ".join(f"{k} x{n}" for k, n in sorted(kinds.items())))
    for report, path in zip(reports, written):
        print(f"  {report.manager}: {len(report.results)} stuck "
              f"({report.own_count} assigned, {report.unassigned_count} unassigned) -> {path}")
    print(f"  Office manager: data quality notes -> {dq_path}")
    return written


def main(argv=None) -> int:
    """Exit codes: 0 = reports written, 1 = no usable applications, 2 = can't run."""
    args = parse_args(argv)
    ctx = EvaluationContext(
        as_of=args.as_of or date.today(),
        stale_days=args.stale_days,
        grace_days=args.grace_days,
    )
    try:
        run(args.csv, ctx, args.out_dir, args.page_size)
    except InputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except NoApplications as exc:
        print(f"warning: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:  # e.g. the output folder can't be written
        print(f"error: can't write to {args.out_dir}: {exc.strerror or exc}", file=sys.stderr)
        return 2
    return 0
