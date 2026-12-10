"""Command-line entry point: ``python -m stuck_report [options] [CSV]``."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import date
from pathlib import Path

from .dedupe import build_applications
from .normalize import load_records
from .render import render_data_quality, render_report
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
    p.add_argument("--grace-days", type=_non_negative, default=1,
                   help="rules (a)/(b): stuck if waiting MORE than this many days (default: %(default)s)")
    return p.parse_args(argv)


def run(csv_path: str | Path, ctx: EvaluationContext, out_dir: str | Path) -> list[Path]:
    """Run the whole pipeline. Returns the paths of the reports written."""
    csv_path = Path(csv_path)
    records, issues = load_records(csv_path)
    apps, dedupe_issues = build_applications(records)
    issues += dedupe_issues
    stuck = find_stuck(apps, ctx)
    reports = build_reports(apps, issues, stuck, ctx, csv_path.name)

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    written = []
    for report in reports:
        path = out / report_filename(report.manager)
        path.write_text(render_report(report), encoding="utf-8")
        written.append(path)
    dq_path = out / DATA_QUALITY_FILENAME
    dq_path.write_text(render_data_quality(issues, summarize_unassigned(apps, stuck),
                                           csv_path.name, ctx), encoding="utf-8")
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
    args = parse_args(argv)
    ctx = EvaluationContext(
        as_of=args.as_of or date.today(),
        stale_days=args.stale_days,
        grace_days=args.grace_days,
    )
    run(args.csv, ctx, args.out_dir)
    return 0
