"""Tests for the stuck_report package. Run with: python3 -m unittest -v"""

from __future__ import annotations

import argparse
import csv
import io
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date
from pathlib import Path

from stuck_report import rules as rules_mod
from stuck_report.cli import _unique_filenames, main, parse_manager_list
from stuck_report.dedupe import build_applications
from stuck_report.normalize import (
    ASSESSMENT_COMPLETED,
    INTERVIEW_REQUESTED,
    INTERVIEW_SCHEDULED,
    NEW_CANDIDATE,
    OFFER_SENT,
    REJECTED,
    SEND_ASSESSMENT,
    Record,
    InputError,
    is_stdin,
    load_records,
    normalize_status,
    unify_manager_names,
    parse_date,
    parse_score,
    sort_name,
)
from stuck_report.render import render_data_quality, render_report
from stuck_report.report import build_reports, report_filename, summarize_unassigned
from stuck_report.rules import (
    EvaluationContext,
    Match,
    StuckRule,
    evaluate,
    find_stuck,
)

ROOT = Path(__file__).resolve().parent.parent
SAMPLE_CSV = ROOT / "tests" / "data" / "sample_applicants.csv"  # invented names
AS_OF = date(2026, 11, 30)
CTX = EvaluationContext(as_of=AS_OF)
HEADER = ["Candidate Name", "Email", "Job Title", "Hiring Manager", "Status",
          "Status Date", "Assessment Score"]


def rec(row, name="Ann Doe", job="Plumber", status=NEW_CANDIDATE, when=None,
        manager="Owen Price", score=None) -> Record:
    return Record(row, name, f"{name.lower().replace(' ', '.')}@example.com", job,
                  manager, status, when, score)


def write_csv(rows) -> Path:
    tmp = tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, newline="")
    with tmp:
        w = csv.writer(tmp)
        w.writerow(HEADER)
        w.writerows(rows)
    return Path(tmp.name)


def write_raw(data: bytes) -> Path:
    tmp = tempfile.NamedTemporaryFile("wb", suffix=".csv", delete=False)
    with tmp:
        tmp.write(data)
    return Path(tmp.name)


HEADER_LINE = ",".join(HEADER).encode()
ROW = b"Al Bo,al@x.com,Plumber,Leah Varga,Send Assessment,2026-11-01,"


def run_cli(path, *extra):
    """Run the CLI quietly. Returns (exit code, stderr text, files written)."""
    out = Path(tempfile.mkdtemp())
    err = io.StringIO()
    from contextlib import redirect_stderr
    with redirect_stdout(io.StringIO()), redirect_stderr(err):
        code = main([str(path), "--as-of", "2026-11-30", "--out-dir", str(out), *extra])
    return code, err.getvalue(), sorted(p.name for p in out.iterdir())


def one_app(**kw):
    apps, _ = build_applications([rec(2, **kw)])
    return apps[0]


# --------------------------------------------------------------------------
# normalize
# --------------------------------------------------------------------------


class ParseDateTests(unittest.TestCase):
    def test_all_source_formats(self):
        for text in ("2026-11-12", "12 Nov 2026", "11/12/2026", "12 November 2026"):
            self.assertEqual(parse_date(text), date(2026, 11, 12), text)

    def test_slash_dates_are_month_first(self):
        self.assertEqual(parse_date("11/30/2026"), date(2026, 11, 30))
        self.assertIsNone(parse_date("30/11/2026"))

    def test_blank_and_garbage(self):
        self.assertIsNone(parse_date(""))
        self.assertIsNone(parse_date("   "))
        self.assertIsNone(parse_date("next tuesday"))

    def test_surrounding_whitespace(self):
        self.assertEqual(parse_date("  2026-11-01 "), date(2026, 11, 1))


class NormalizeStatusTests(unittest.TestCase):
    def test_casing_is_made_consistent(self):
        for raw in ("New candidate", "new CANDIDATE", "  New   Candidate "):
            self.assertEqual(normalize_status(raw), NEW_CANDIDATE)

    def test_unknown_status(self):
        self.assertIsNone(normalize_status("Hired"))


class LoadRecordsTests(unittest.TestCase):
    def test_bad_rows_become_issues_not_crashes(self):
        path = write_csv([
            ["A B", "a.b@example.com", "Plumber", "", "Hired", "2026-11-01", ""],
            ["", "x@example.com", "Plumber", "", "Rejected", "", ""],
            ["C D", "C.D@Example.com", "Plumber", " ", "new candidate", "someday", "70"],
        ])
        records, issues = load_records(path)
        self.assertEqual([i.kind for i in issues],
                         ["status-unrecognized", "row-incomplete", "date-unparseable"])
        self.assertEqual(len(records), 1)
        r = records[0]
        self.assertEqual((r.email, r.hiring_manager, r.status, r.status_date, r.score),
                         ("c.d@example.com", None, NEW_CANDIDATE, None, 70))

    def test_missing_column_is_an_error(self):
        with self.assertRaisesRegex(InputError, "missing column.*Columns found: 'Candidate Name', 'Email'"):
            load_records(write_raw(b"Candidate Name,Email\n"))


# --------------------------------------------------------------------------
# Blank, malformed and unusual input
# --------------------------------------------------------------------------


class RobustInputTests(unittest.TestCase):
    def test_empty_and_whitespace_files(self):
        for data in (b"", b"\n\n  \n", b"\xef\xbb\xbf"):
            with self.assertRaisesRegex(InputError, "empty"):
                load_records(write_raw(data))

    def test_missing_file_and_folder(self):
        with self.assertRaisesRegex(InputError, "file not found"):
            load_records("/nonexistent/applicants.csv")
        with self.assertRaisesRegex(InputError, "is a folder"):
            load_records(tempfile.mkdtemp())

    def test_header_only_and_blank_rows_give_no_records(self):
        # ",,,,,," is how spreadsheets save an empty row: skipped like a blank line.
        for data in (HEADER_LINE + b"\n", HEADER_LINE + b"\n\n\n", HEADER_LINE + b"\n,,,,,,\n"):
            records, issues = load_records(write_raw(data))
            self.assertEqual((records, issues), ([], []))
        records, issues = load_records(write_raw(HEADER_LINE + b"\n,,Plumber,,,,\n"))
        self.assertEqual(records, [])
        self.assertEqual([i.kind for i in issues], ["row-incomplete"])

    def test_headers_matched_ignoring_case_spacing_order_and_extras(self):
        data = (b"\xef\xbb\xbf  status ,CANDIDATE NAME,Extra,email,job title,Hiring Manager,"
                b"Status Date,Assessment Score\r\n"
                b"Send Assessment,Al Bo,zzz,al@x.com,Plumber,Leah Varga,2026-11-01,\r\n")
        records, issues = load_records(write_raw(data))
        self.assertEqual(issues, [])
        self.assertEqual((records[0].name, records[0].status, records[0].hiring_manager),
                         ("Al Bo", SEND_ASSESSMENT, "Leah Varga"))

    def test_ragged_rows_flagged(self):
        data = HEADER_LINE + b"\nAl Bo,al@x.com,Plumber,Leah Varga,Send Assessment\n" + ROW + b",X,Y\n"
        records, issues = load_records(write_raw(data))
        self.assertEqual(len(records), 2)  # short row: missing date/score treated as blank
        self.assertIsNone(records[0].status_date)
        messages = [i.message for i in issues if i.kind == "row-malformed"]
        self.assertIn("line 2 has 5 values but the header has 7. The missing values", messages[0])
        self.assertIn("line 3 has 9 values but the header has 7. The extra values", messages[1])

    def test_short_row_without_status_is_explained(self):
        records, issues = load_records(write_raw(HEADER_LINE + b"\nAl Bo,al@x.com,Plumber\n"))
        self.assertEqual(records, [])
        self.assertIn("line 2 has no status", issues[-1].message)

    def test_unmatched_quote_flagged_with_starting_line(self):
        data = (HEADER_LINE + b"\n" + ROW.replace(b",Send", b',"Send') + b"\n" + ROW + b"\n")
        records, issues = load_records(write_raw(data))
        self.assertEqual(records, [])
        self.assertIn("Lines 2-3 were read as one row", issues[0].message)

    def test_unmatched_quote_in_huge_file_is_a_clear_error(self):
        rows = [ROW.replace(b"Al Bo", f"P{i} Q".encode()) for i in range(6000)]
        rows[3] = rows[3].replace(b",Send", b',"Send')
        data = HEADER_LINE + b"\n" + b"\n".join(rows) + b"\n"
        with self.assertRaisesRegex(InputError, "unmatched quote mark; check line 5"):
            load_records(write_raw(data))

    def test_windows_1252_file_is_read(self):
        data = HEADER_LINE + b"\nJos\xe9 Pe\xf1a,j@x.com,Plumber,Leah Varga,Send Assessment,2026-11-01,\n"
        records, issues = load_records(write_raw(data))
        self.assertEqual(records[0].name, "José Peña")
        self.assertEqual([i.kind for i in issues], ["encoding"])
        self.assertTrue(issues[0].is_global)

    def test_odd_scores_never_crash(self):
        for raw, expected in (("inf", None), ("-inf", None), ("nan", None), ("abc", None),
                              ("85.0", 85), (" 72 ", 72), ("1e2", 100)):
            self.assertEqual(parse_score(raw), expected, raw)
        records, issues = load_records(write_raw(HEADER_LINE + b"\n" + ROW + b"inf\n"))
        self.assertIsNone(records[0].score)
        self.assertEqual([i.kind for i in issues], ["score-unparseable"])

    def test_manager_spellings_unified(self):
        recs = [rec(2, name="A A", manager="Leah Varga"), rec(3, name="B B", manager="leah varga"),
                rec(4, name="C C", manager="Leah-Varga"), rec(5, name="D D", manager="Leah Varga"),
                rec(6, name="E E", manager=None), rec(7, name="F F", manager="Owen Price")]
        unified, issues = unify_manager_names(recs)
        self.assertEqual([r.hiring_manager for r in unified],
                         ["Leah Varga", "Leah Varga", "Leah Varga", "Leah Varga", None, "Owen Price"])
        self.assertEqual(len(issues), 1)
        self.assertIn('"Leah Varga" (2)', issues[0].message)

    def test_unique_filenames(self):
        self.assertEqual(_unique_filenames(["!!!", "???", "Leah Varga"]),
                         ["stuck_candidates_report.html", "stuck_candidates_report_2.html",
                          "stuck_candidates_leah_varga.html"])

    def test_cli_exit_codes(self):
        code, err, files = run_cli(write_raw(b""))
        self.assertEqual((code, files), (2, []))
        self.assertIn("error:", err)
        self.assertNotIn("Traceback", err)

        code, err, files = run_cli(write_raw(HEADER_LINE + b"\n"))
        self.assertEqual((code, files), (1, ["data_quality_notes.html"]))
        self.assertIn("no usable applications", err)

        code, err, files = run_cli(write_raw(HEADER_LINE + b"\n" + ROW + b"\n"))
        self.assertEqual((code, files), (0, ["data_quality_notes.html",
                                             "stuck_candidates_leah_varga.html"]))

    def test_cli_unwritable_output(self):
        not_a_dir = write_raw(b"x")  # a file where the output folder should be
        err = io.StringIO()
        from contextlib import redirect_stderr
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            code = main([str(SAMPLE_CSV), "--out-dir", str(not_a_dir)])
        self.assertEqual(code, 2)
        self.assertIn("can't write to", err.getvalue())


class ManagerSelectionTests(unittest.TestCase):
    def test_parse_manager_list(self):
        cases = {
            "Leah Varga,Owen Price": ["Leah Varga", "Owen Price"],       # what the shell passes
            '"Leah Varga","Owen Price"': ["Leah Varga", "Owen Price"],   # quotes kept, e.g. in a script
            " Leah  Varga , ,Owen Price, ": ["Leah Varga", "Owen Price"],
            '"Varga, Leah",Owen Price': ["Varga, Leah", "Owen Price"],    # comma inside a name
            "Leah Varga,leah varga,Leah-Varga": ["Leah Varga"],                   # same person once
        }
        for text, expected in cases.items():
            self.assertEqual(parse_manager_list(text), expected, text)
        for empty in ("", ",", " , "):
            with self.assertRaises(argparse.ArgumentTypeError):
                parse_manager_list(empty)

    def test_selected_managers_only(self):
        code, _, files = run_cli(SAMPLE_CSV, "--hiring-managers", "Owen Price")
        self.assertEqual((code, files), (0, ["data_quality_notes.html",
                                             "stuck_candidates_owen_price.html"]))
        code, _, files = run_cli(SAMPLE_CSV, "--hiring-managers", '"Leah Varga","Owen Price"')
        self.assertEqual(len(files), 3)

    def test_names_match_ignoring_case_and_spacing(self):
        code, _, files = run_cli(SAMPLE_CSV, "--hiring-managers", "  leah   VARGA ")
        self.assertIn("stuck_candidates_leah_varga.html", files)

    def test_unknown_manager_is_an_error_and_writes_nothing(self):
        code, err, files = run_cli(SAMPLE_CSV, "--hiring-managers", "Leah Vargo,Owen Price")
        self.assertEqual((code, files), (2, []))
        self.assertIn("no hiring manager called 'Leah Vargo'", err)
        self.assertIn("Hiring managers in the file: Leah Varga, Owen Price.", err)


class StdoutTests(unittest.TestCase):
    def capture(self, *args):
        out, err = io.StringIO(), io.StringIO()
        from contextlib import redirect_stderr
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = main([str(SAMPLE_CSV), "--as-of", "2026-11-30", *args])
            except SystemExit as exc:  # argparse usage errors
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def test_one_manager_to_stdout(self):
        before = sorted(Path.cwd().iterdir())
        code, out, err = self.capture("--hiring-managers", "Leah Varga", "--stdout")
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("<!DOCTYPE html>"))
        self.assertTrue(out.rstrip().endswith("</html>"))
        self.assertEqual(out.count("<tr data-i="), 24)
        self.assertIn("Stuck candidates: Leah Varga", out)
        self.assertNotIn("usable rows", out)            # the summary goes to stderr...
        self.assertIn("Leah Varga: 24 stuck", err)
        self.assertIn("-> standard output", err)
        self.assertEqual(sorted(Path.cwd().iterdir()), before)   # ...and no files are written

    def test_stdout_needs_exactly_one_manager(self):
        for args in ([], ["--hiring-managers", "Leah Varga,Owen Price"]):
            code, out, err = self.capture("--stdout", *args)
            self.assertEqual((code, out), (2, ""))
            self.assertIn("exactly one name", err)

    def test_stdout_and_out_dir_conflict(self):
        code, out, err = self.capture("--stdout", "--hiring-managers", "Leah Varga", "--out-dir", "x")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("not both", err)

    def test_no_usable_rows_writes_nothing_to_stdout(self):
        out, err = io.StringIO(), io.StringIO()
        from contextlib import redirect_stderr
        with redirect_stdout(out), redirect_stderr(err):
            code = main([str(write_raw(HEADER_LINE + b"\n")), "--stdout",
                         "--hiring-managers", "Leah Varga"])
        self.assertEqual((code, out.getvalue()), (1, ""))

    def test_real_pipe_is_pure_html_and_survives_early_close(self):
        """In a real process: stdout is only HTML, and a reader that stops early is fine."""
        import subprocess
        cmd = [sys.executable, "-m", "stuck_report", str(SAMPLE_CSV), "--as-of", "2026-11-30",
               "--hiring-managers", "Owen Price", "--stdout"]
        done = subprocess.run(cmd, capture_output=True, cwd=ROOT, timeout=60)
        self.assertEqual(done.returncode, 0)
        self.assertTrue(done.stdout.startswith(b"<!DOCTYPE html>"))
        self.assertTrue(done.stdout.rstrip().endswith(b"</html>"))
        self.assertIn(b"Owen Price: 15 stuck", done.stderr)

        big = write_raw(HEADER_LINE + b"\n" + b"\n".join(
            ROW.replace(b"Al Bo", f"P{i} Q".encode()) for i in range(20_000)) + b"\n")
        with subprocess.Popen([sys.executable, "-m", "stuck_report", str(big), "--as-of",
                                 "2026-11-30", "--hiring-managers", "Leah Varga", "--stdout"],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=ROOT) as proc:
            proc.stdout.read(100)
            proc.stdout.close()                      # reader stops early, like `| head`
            err = proc.stderr.read()
            self.assertEqual(proc.wait(timeout=60), 1)
            self.assertNotIn(b"Traceback", err)


class StdinTests(unittest.TestCase):
    """``-`` as the CSV path reads standard input."""

    def run_with_stdin(self, data, *args, stdin=None):
        """Run main() with ``data`` (bytes) on stdin. Returns (code, stdout, stderr)."""
        from contextlib import redirect_stderr
        from unittest import mock
        if stdin is None:
            stdin = io.TextIOWrapper(io.BytesIO(data), encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "stdin", stdin), redirect_stdout(out), redirect_stderr(err):
            code = main(["-", "--as-of", "2026-11-30", *args])
        return code, out.getvalue(), err.getvalue()

    def test_same_report_as_from_the_file(self):
        code, out, err = self.run_with_stdin(SAMPLE_CSV.read_bytes(),
                                             "--hiring-managers", "Leah Varga", "--stdout")
        self.assertEqual(code, 0)
        self.assertEqual(out.count("<tr data-i="), 24)
        self.assertIn("from standard input", out)
        self.assertIn("Leah Varga: 24 stuck", err)

    def test_writes_files_and_names_the_source(self):
        out_dir = Path(tempfile.mkdtemp())
        code, _, _ = self.run_with_stdin(SAMPLE_CSV.read_bytes(), "--out-dir", str(out_dir))
        self.assertEqual(code, 0)
        self.assertEqual(len(list(out_dir.iterdir())), 3)
        self.assertIn("For the office manager · standard input",
                      (out_dir / "data_quality_notes.html").read_text(encoding="utf-8"))

    def test_bytes_are_decoded_like_a_file(self):
        """Raw bytes are read, so a Windows-1252 export is detected and noted."""
        data = HEADER_LINE + b"\n" + ROW.replace(b"Al Bo", b"Jos\xe9 Pe\xf1a") + b"\n"
        code, out, _ = self.run_with_stdin(data, "--hiring-managers", "Leah Varga", "--stdout")
        self.assertEqual(code, 0)
        self.assertIn("José Peña", out)
        with mock_stdin(data):
            _, issues = load_records("-")
        self.assertEqual([i.kind for i in issues], ["encoding"])
        self.assertIn("standard input is not UTF-8", issues[0].message)

    def test_text_stream_without_buffer(self):
        code, out, _ = self.run_with_stdin(None, "--hiring-managers", "Leah Varga", "--stdout",
                                           stdin=io.StringIO(SAMPLE_CSV.read_text(encoding="utf-8")))
        self.assertEqual((code, out.count("<tr data-i=")), (0, 24))

    def test_bad_input_on_stdin(self):
        cases = [
            (b"", "standard input is empty"),
            (b"a,b\n1,2\n", "standard input is missing column(s)"),
            (HEADER_LINE + b"\n" + ROW + b"\n", "no hiring manager called 'X' in standard input"),
        ]
        for data, message in cases:
            code, out, err = self.run_with_stdin(data, "--hiring-managers", "X", "--stdout")
            self.assertEqual((code, out), (2, ""), message)
            self.assertIn(message, err)
            self.assertNotIn("Traceback", err)

    def test_closed_stdin(self):
        code, _, err = self.run_with_stdin(None, "--stdout", "--hiring-managers", "Leah Varga",
                                           stdin=_ClosedStdin())
        self.assertEqual(code, 2)
        self.assertIn("error: standard input", err)

    def test_only_the_string_dash_means_stdin(self):
        self.assertTrue(is_stdin("-"))
        for other in (Path("-"), "./-", "--", "-.csv"):
            self.assertFalse(is_stdin(other), other)
        folder = Path(tempfile.mkdtemp())
        (folder / "-").write_bytes(HEADER_LINE + b"\n" + ROW + b"\n")
        records, _ = load_records(str(folder / "-"))   # a file really called "-"
        self.assertEqual(len(records), 1)

    def test_real_pipe(self):
        import subprocess
        cmd = [sys.executable, "-m", "stuck_report", "-", "--as-of", "2026-11-30",
               "--hiring-managers", "Owen Price", "--stdout"]
        done = subprocess.run(cmd, input=SAMPLE_CSV.read_bytes(), capture_output=True,
                              cwd=ROOT, timeout=60)
        self.assertEqual(done.returncode, 0)
        self.assertEqual(done.stdout.count(b"<tr data-i="), 15)
        self.assertIn(b"Owen Price: 15 stuck", done.stderr)


class _ClosedStdin(io.StringIO):
    def __init__(self):
        super().__init__()
        self.close()


def mock_stdin(data: bytes):
    from unittest import mock
    return mock.patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(data), encoding="utf-8"))


class ScaleTests(unittest.TestCase):
    def test_ten_thousand_rows(self):
        """10K messy rows run end to end in well under the time a person would notice."""
        import random
        import time
        rnd = random.Random(1)
        jobs = [("Plumber", "Owen Price"), ("Electrician", ""), ("Office Assistant", "Leah Varga")]
        statuses = ["New candidate", "Send Assessment", "Assessment Completed",
                    "Interview Requested", "Interview Scheduled", "Offer Sent", "Rejected"]
        lines = [",".join(HEADER)]
        for i in range(10_000):
            job, mgr = rnd.choice(jobs)
            d = date(2026, 10, 1).toordinal() + rnd.randint(0, 60)
            ds = date.fromordinal(d).strftime(rnd.choice(["%Y-%m-%d", "%d %b %Y", "%m/%d/%Y"]))
            lines.append(f"First{i % 500} Last{i % 700},p{i % 4000}@x.com,{job},{mgr},"
                         f"{rnd.choice(statuses)},{ds},{rnd.choice(['', '72', '85'])}")
        path = write_raw(("\n".join(lines) + "\n").encode())
        start = time.perf_counter()
        code, err, files = run_cli(path)
        elapsed = time.perf_counter() - start
        self.assertEqual(code, 0, err)
        self.assertEqual(files, ["data_quality_notes.html", "stuck_candidates_leah_varga.html",
                                 "stuck_candidates_owen_price.html"])
        self.assertLess(elapsed, 20)  # ~1 s in practice; generous bound for slow machines


# --------------------------------------------------------------------------
# dedupe
# --------------------------------------------------------------------------


class DedupeTests(unittest.TestCase):
    def test_exact_duplicate_removed(self):
        d = date(2026, 11, 12)
        apps, issues = build_applications([rec(5, status=SEND_ASSESSMENT, when=d),
                                           rec(47, status=SEND_ASSESSMENT, when=d)])
        self.assertEqual(len(apps), 1)
        self.assertEqual(apps[0].source_rows, (5, 47))
        self.assertEqual([i.kind for i in issues], ["duplicate-removed"])

    def test_late_new_candidate_dropped(self):
        # Like Teo Holm / HVAC: Offer Sent 11/24, then New Candidate 11/30.
        apps, issues = build_applications([
            rec(24, status=NEW_CANDIDATE, when=date(2026, 11, 30), score=85),
            rec(25, status=OFFER_SENT, when=date(2026, 11, 24), score=85),
        ])
        self.assertEqual(apps[0].status, OFFER_SENT)
        self.assertEqual(apps[0].current_row, 25)
        self.assertIn("invalid-transition-dropped", [i.kind for i in issues])

    def test_new_candidate_after_rejection_is_reapplication(self):
        apps, issues = build_applications([
            rec(2, status=REJECTED, when=date(2026, 10, 1)),
            rec(3, status=NEW_CANDIDATE, when=date(2026, 11, 20)),
        ])
        self.assertEqual(apps[0].status, NEW_CANDIDATE)
        self.assertNotIn("invalid-transition-dropped", [i.kind for i in issues])

    def test_earliest_new_candidate_is_kept_and_latest_wins(self):
        apps, issues = build_applications([
            rec(2, status=NEW_CANDIDATE, when=date(2026, 11, 1)),
            rec(3, status=SEND_ASSESSMENT, when=date(2026, 11, 5)),
        ])
        self.assertEqual(apps[0].status, SEND_ASSESSMENT)
        self.assertEqual([i.kind for i in issues], ["history-collapsed"])

    def test_different_jobs_are_different_applications(self):
        apps, _ = build_applications([
            rec(2, job="Plumber", manager="Owen Price"),
            rec(3, job="Electrician", manager=None),
        ])
        self.assertEqual(len(apps), 2)
        self.assertEqual(sorted(a.is_unassigned for a in apps), [False, True])

    def test_manager_filled_from_other_row(self):
        apps, issues = build_applications([
            rec(2, status=NEW_CANDIDATE, when=date(2026, 11, 1), manager="Leah Varga"),
            rec(3, status=SEND_ASSESSMENT, when=date(2026, 11, 5), manager=None),
        ])
        self.assertEqual(apps[0].hiring_manager, "Leah Varga")
        self.assertIn("manager-filled", [i.kind for i in issues])

    def test_conflict_with_missing_date_is_flagged(self):
        _, issues = build_applications([
            rec(2, status=SEND_ASSESSMENT, when=None),
            rec(3, status=ASSESSMENT_COMPLETED, when=date(2026, 11, 5)),
        ])
        self.assertIn("conflict-unverified", [i.kind for i in issues])

    def test_pre_assessment_score_kept_and_flagged(self):
        apps, issues = build_applications([rec(2, status=SEND_ASSESSMENT,
                                               when=date(2026, 11, 5), score=72)])
        self.assertEqual(apps[0].score, 72)
        self.assertIn("score-before-assessment", [i.kind for i in issues])

    def test_missing_date_flagged(self):
        app = one_app(status=OFFER_SENT, when=None, score=90)
        self.assertTrue(app.flags)


# --------------------------------------------------------------------------
# rules
# --------------------------------------------------------------------------


def rule_ids(app, ctx=CTX):
    res = evaluate(app, ctx)
    return [r.id for r, _ in res.matches] if res else []


class RuleTests(unittest.TestCase):
    def days_ago(self, n):
        return date.fromordinal(AS_OF.toordinal() - n)

    def test_a_respects_one_day_grace(self):
        self.assertEqual(rule_ids(one_app(status=ASSESSMENT_COMPLETED, when=self.days_ago(1))), [])
        self.assertEqual(rule_ids(one_app(status=ASSESSMENT_COMPLETED, when=self.days_ago(2))),
                         ["assessment-no-followup"])

    def test_b_respects_one_day_grace(self):
        self.assertEqual(rule_ids(one_app(status=INTERVIEW_REQUESTED, when=self.days_ago(1))), [])
        self.assertEqual(rule_ids(one_app(status=INTERVIEW_REQUESTED, when=self.days_ago(2))),
                         ["interview-not-started"])

    def test_c_is_more_than_seven_days(self):
        self.assertEqual(rule_ids(one_app(status=SEND_ASSESSMENT, when=self.days_ago(7))), [])
        self.assertEqual(rule_ids(one_app(status=SEND_ASSESSMENT, when=self.days_ago(8))),
                         ["status-stale"])

    def test_specific_rule_is_primary_when_both_apply(self):
        res = evaluate(one_app(status=ASSESSMENT_COMPLETED, when=self.days_ago(10)), CTX)
        self.assertEqual([r.id for r, _ in res.matches],
                         ["assessment-no-followup", "status-stale"])
        self.assertEqual(res.primary.id, "assessment-no-followup")
        self.assertEqual(res.days, 10)
        self.assertIn("request an interview", res.next_action)

    def test_rejected_is_never_stuck(self):
        self.assertEqual(rule_ids(one_app(status=REJECTED, when=self.days_ago(100))), [])

    def test_offer_sent_can_be_stuck(self):
        res = evaluate(one_app(status=OFFER_SENT, when=self.days_ago(12)), CTX)
        self.assertEqual(res.primary.id, "status-stale")
        self.assertIn("tell the office manager", res.next_action)

    def test_key_text_uses_thresholds(self):
        by_id = {r.id: r for r in rules_mod.RULES}
        self.assertIn("2+ days", by_id["assessment-no-followup"].describe(CTX))
        self.assertIn("8+ days", by_id["status-stale"].describe(CTX))
        self.assertIn("4+ days", by_id["status-stale"].describe(EvaluationContext(AS_OF, stale_days=3)))

    def test_missing_date_still_listed_with_unknown_days(self):
        res = evaluate(one_app(status=INTERVIEW_REQUESTED, when=None), CTX)
        self.assertEqual([r.id for r, _ in res.matches],
                         ["interview-not-started", "status-stale"])
        self.assertIsNone(res.days)

    def test_d_score_before_assessment_flags_immediately(self):
        for status in (NEW_CANDIDATE, SEND_ASSESSMENT):
            res = evaluate(one_app(status=status, when=AS_OF, score=72), CTX)
            self.assertEqual(res.primary.id, "score-before-assessment", status)
            self.assertEqual(res.matches[0][1].note, "Score on file: 72")
            self.assertEqual(res.days, 0)
            self.assertIn("fix the status or have the score removed", res.next_action)

    def test_d_takes_priority_over_stale(self):
        res = evaluate(one_app(status=SEND_ASSESSMENT, when=self.days_ago(18), score=72), CTX)
        self.assertEqual([r.id for r, _ in res.matches],
                         ["score-before-assessment", "status-stale"])

    def test_d_needs_both_score_and_pre_assessment_status(self):
        self.assertEqual(rule_ids(one_app(status=SEND_ASSESSMENT, when=AS_OF)), [])
        self.assertEqual(rule_ids(one_app(status=ASSESSMENT_COMPLETED, when=AS_OF, score=72)), [])
        self.assertEqual(rule_ids(one_app(status=REJECTED, when=AS_OF, score=72)), [])

    def test_thresholds_are_configurable(self):
        app = one_app(status=SEND_ASSESSMENT, when=self.days_ago(4))
        self.assertEqual(rule_ids(app), [])
        self.assertEqual(rule_ids(app, EvaluationContext(AS_OF, stale_days=3)), ["status-stale"])

    def test_future_date_counts_as_zero_days(self):
        res = evaluate(one_app(status=ASSESSMENT_COMPLETED, when=date(2026, 12, 5)), CTX)
        self.assertIsNone(res)

    def test_sorted_by_last_then_first_name_then_job(self):
        stale = self.days_ago(20)
        apps, _ = build_applications([
            rec(2, name="Zoe Adams", status=SEND_ASSESSMENT, when=stale),
            rec(3, name="alba gallo", status=SEND_ASSESSMENT, when=None),   # case-insensitive
            rec(4, name="Bob Adams", status=SEND_ASSESSMENT, when=self.days_ago(9)),
            rec(5, name="Alba Gallo", job="Electrician", status=SEND_ASSESSMENT, when=stale),
            rec(6, name="Cy Brandt", status=SEND_ASSESSMENT, when=stale),
        ])
        got = [(r.app.name, r.app.job_title) for r in find_stuck(apps, CTX)]
        self.assertEqual(got, [("Bob Adams", "Plumber"), ("Zoe Adams", "Plumber"),
                               ("Cy Brandt", "Plumber"), ("Alba Gallo", "Electrician"),
                               ("alba gallo", "Plumber")])

    def test_sort_name(self):
        self.assertEqual(sort_name("Alba Gallo"), ("gallo", "alba"))
        self.assertEqual(sort_name("  Mary Ann  Jessop "), ("jessop", "mary ann"))
        self.assertEqual(sort_name("Cher"), ("cher", ""))

    def test_new_rule_can_be_plugged_in(self):
        """The design point: a new definition of "stuck" is one function."""
        extra = StuckRule(
            id="vip", code="d", label="VIP", description="test", color="#fff",
            text_color="#000", priority=5,
            check=lambda app, ctx: Match() if app.name == "Ann Doe" else None,
            action=lambda app: "Call them today.",
        )
        app = one_app(status=SEND_ASSESSMENT, when=self.days_ago(10))
        res = evaluate(app, CTX, rules=[*rules_mod.RULES, extra])
        self.assertEqual([r.id for r, _ in res.matches], ["vip", "status-stale"])
        self.assertEqual(res.next_action, "Call them today.")

    def test_duplicate_rule_id_rejected(self):
        with self.assertRaises(ValueError):
            rules_mod.stuck_rule(id="status-stale", code="z", label="", description="",
                                 color="", text_color="", priority=1)(lambda a, c: None)


# --------------------------------------------------------------------------
# report + render
# --------------------------------------------------------------------------


class ReportTests(unittest.TestCase):
    def test_unassigned_summary_detects_fully_unassigned_job(self):
        apps, _ = build_applications([
            rec(2, name="A A", job="Electrician", manager=None),
            rec(3, name="B B", job="Electrician", manager=None),
            rec(4, name="C C", job="Plumber", manager=None),
            rec(5, name="D D", job="Plumber", manager="Owen Price"),
        ])
        s = summarize_unassigned(apps, [])
        self.assertEqual(s.fully_unassigned_jobs, [("Electrician", 2)])
        self.assertEqual((s.other_unassigned, s.total_unassigned), (1, 3))

    def test_no_managers_at_all_still_produces_a_report(self):
        apps, issues = build_applications([rec(2, manager=None, status=SEND_ASSESSMENT,
                                               when=date(2026, 11, 1))])
        reports = build_reports(apps, issues, find_stuck(apps, CTX), CTX, "x.csv")
        self.assertEqual(len(reports), 1)
        self.assertEqual(len(reports[0].results), 1)

    def test_filename(self):
        self.assertEqual(report_filename("Leah Varga"), "stuck_candidates_leah_varga.html")
        self.assertEqual(report_filename("O'Brien, Pat"), "stuck_candidates_o_brien_pat.html")

    def test_html_escapes_source_values(self):
        apps, issues = build_applications([rec(2, name="<script>x</script>",
                                               status=SEND_ASSESSMENT, when=date(2026, 11, 1),
                                               manager="Leah Varga")])
        report = build_reports(apps, issues, find_stuck(apps, CTX), CTX, "a.csv")[0]
        html = render_report(report)
        self.assertNotIn("<script>x</script>", html)
        self.assertIn("&lt;script&gt;", html)

    def test_empty_report_renders(self):
        apps, issues = build_applications([rec(2, status=REJECTED, when=date(2026, 11, 1))])
        report = build_reports(apps, issues, [], CTX, "a.csv")[0]
        self.assertIn("None of your candidates are stuck", render_report(report))

    def test_data_quality_page_lists_issues(self):
        apps, issues = build_applications([
            rec(5, status=SEND_ASSESSMENT, when=date(2026, 11, 12)),
            rec(47, status=SEND_ASSESSMENT, when=date(2026, 11, 12)),
        ])
        html = render_data_quality(issues, summarize_unassigned(apps, []), "a.csv", CTX)
        self.assertIn("Exact duplicates removed (1)", html)
        self.assertNotIn("Score recorded before", html)
        self.assertIn("row 47 is an exact copy of row 5", html)


# --------------------------------------------------------------------------
# End to end on the real file, as of 2026-11-30
# --------------------------------------------------------------------------

# Worked out by hand from the sample data, not taken from the program's output.
# (name, job) -> sorted rule codes. None in the days column = unknown.
EXPECTED_UNASSIGNED = {
    ("Hugo Jessop", "Electrician"): ("a", "c"),
    ("Esme Bellamy", "Electrician"): ("a", "c"),
    ("Luca Dorsey", "Electrician"): ("c",),
    ("Bruno Castell", "Electrician"): ("c", "d"),       # New Candidate, score 64
    ("Hugo Fairbanks", "Electrician"): ("c", "d"),   # New Candidate, score 85
    ("Alba Jessop", "Electrician"): ("d",),         # Send Assessment 4 days, score 72
    ("Esme Castell", "Electrician"): ("c",),  # Offer Sent, no date
}
EXPECTED_LEAH = {
    ("Kira Ellwood", "Office Assistant"): ("c",),
    ("Paz Dorsey", "Customer Service Rep"): ("b", "c"),  # no date
    ("Nils Abara", "Office Assistant"): ("c", "d"),
    ("Cleo Gallo", "Office Assistant"): ("a",),
    ("Odile Gallo", "Office Assistant"): ("a", "c"),
    ("Paz Gallo", "Customer Service Rep"): ("c",),
    ("Luca Jessop", "Customer Service Rep"): ("a",),
    ("Dario Bellamy", "Customer Service Rep"): ("c",),
    ("Cleo Bellamy", "Office Assistant"): ("c",),
    ("Teo Dorsey", "Office Assistant"): ("c",),
    ("Alba Gallo", "Customer Service Rep"): ("c",),
    ("Ines Iqbal", "Office Assistant"): ("a",),
    ("Selma Iqbal", "Office Assistant"): ("c",),
    ("Alba Castell", "Customer Service Rep"): ("c", "d"),
    ("Quentin Iqbal", "Office Assistant"): ("c", "d"),  # no date, score 85
    ("Teo Jessop", "Office Assistant"): ("d",),         # Send Assessment 1 day, score 72
    ("Mira Holm", "Customer Service Rep"): ("d",),    # New Candidate 2 days, score 85
}
EXPECTED_OWEN = {
    ("Luca Dorsey", "HVAC Technician"): ("b", "c"),  # no date
    ("Cleo Fairbanks", "HVAC Technician"): ("c",),  # no date
    ("Hugo Dorsey", "HVAC Technician"): ("c",),
    ("Rafa Ellwood", "Plumber"): ("c",),  # Interview Scheduled kept; late New Candidate dropped
    ("Rafa Ellwood", "HVAC Technician"): ("a", "c"),
    ("Kira Abara", "Plumber"): ("b", "c"),
    ("Luca Dorsey", "Plumber"): ("b", "c"),
    ("Paz Castell", "Plumber"): ("a",),
}


class EndToEndTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        records, cls.load_issues = load_records(SAMPLE_CSV)
        cls.apps, cls.issues = build_applications(records)
        cls.stuck = find_stuck(cls.apps, CTX)
        cls.reports = {r.manager: r for r in build_reports(
            cls.apps, cls.load_issues + cls.issues, cls.stuck, CTX, SAMPLE_CSV.name)}

    @staticmethod
    def as_map(results):
        return {(r.app.name, r.app.job_title): tuple(sorted(m[0].code for m in r.matches))
                for r in results}

    def test_application_count(self):
        # 47 rows - 1 exact duplicate - 2 bad "New Candidate" rows = 44
        self.assertEqual(len(self.apps), 44)
        self.assertEqual(self.load_issues, [])

    def test_conflicting_duplicates_resolved(self):
        by_key = {(a.name, a.job_title): a for a in self.apps}
        self.assertEqual(by_key[("Rafa Ellwood", "Plumber")].status, INTERVIEW_SCHEDULED)
        self.assertEqual(by_key[("Teo Holm", "HVAC Technician")].status, OFFER_SENT)
        self.assertEqual(by_key[("Hugo Dorsey", "HVAC Technician")].source_rows, (5, 47))

    def test_one_report_per_manager(self):
        self.assertEqual(sorted(self.reports), ["Leah Varga", "Owen Price"])

    def test_leah_report(self):
        self.assertEqual(self.as_map(self.reports["Leah Varga"].results),
                         {**EXPECTED_LEAH, **EXPECTED_UNASSIGNED})

    def test_owen_report(self):
        self.assertEqual(self.as_map(self.reports["Owen Price"].results),
                         {**EXPECTED_OWEN, **EXPECTED_UNASSIGNED})

    def test_electrician_flagged_as_fully_unassigned(self):
        u = self.reports["Leah Varga"].unassigned
        self.assertEqual(u.fully_unassigned_jobs, [("Electrician", 10)])
        self.assertEqual(u.stuck_unassigned, 7)
        for report in self.reports.values():
            self.assertIn("No Electrician application has a hiring manager",
                          render_report(report))

    def test_tables_in_last_name_order(self):
        names = [r.app.name for r in self.reports["Owen Price"].own_results]
        self.assertEqual(names, ["Kira Abara", "Paz Castell", "Hugo Dorsey", "Luca Dorsey", "Luca Dorsey",
                                 "Rafa Ellwood", "Rafa Ellwood", "Cleo Fairbanks"])
        jobs = [r.app.job_title for r in self.reports["Owen Price"].own_results]
        self.assertEqual(jobs[3:7], ["HVAC Technician", "Plumber", "HVAC Technician", "Plumber"])
        names = [r.app.name for r in self.reports["Leah Varga"].unassigned_results]
        self.assertEqual(names, ["Esme Bellamy", "Bruno Castell", "Esme Castell", "Luca Dorsey",
                                 "Hugo Fairbanks", "Alba Jessop", "Hugo Jessop"])

    def test_score_shown_only_for_status_mismatch(self):
        html = render_report(self.reports["Leah Varga"])
        self.assertEqual(html.count("Score on file:"), 8)  # 5 of Leah's + 3 unassigned
        self.assertIn("Status: Send Assessment<br><b>Score on file: 72</b>", html)
        self.assertEqual(self.as_map(self.stuck).get(("Teo Holm", "HVAC Technician")), None)

    def test_tables_are_sortable(self):
        html = render_report(self.reports["Owen Price"])
        self.assertEqual(html.count('<table class="sortable" data-page-size="25"'), 2)
        self.assertEqual(html.count('<button type="button">'), 10)  # 5 headings x 2 tables
        self.assertIn('aria-sort="ascending"><button type="button">Candidate', html)
        self.assertIn('data-type="number"><button type="button">Days stuck', html)
        self.assertIn("<script>", html)
        # Sort keys: candidate by "last, first | job"; unknown days are empty.
        self.assertIn('data-sort="dorsey, luca | plumber"', html)
        self.assertIn('class="days" data-sort="19">19<', html)
        self.assertIn('class="days" data-sort="">Unknown*<', html)
        # Rows carry their default (name-order) position for tie-breaking.
        self.assertIn('<tr data-i="0">', html)

    def test_data_quality_page_has_no_script(self):
        html = render_data_quality([], summarize_unassigned(self.apps, []), "a.csv", CTX)
        self.assertNotIn("<script>", html)

    def test_page_splits_own_and_unassigned_one_reason_per_row(self):
        html = render_report(self.reports["Owen Price"])
        self.assertIn("Your candidates (8)", html)
        self.assertIn("Unassigned candidates (7)", html)
        self.assertEqual(html.count('<td class="why '), 15)  # one reason cell per row
        self.assertEqual(html.count(' class="unassigned">\n  <td class="candidate"'), 7)
        self.assertNotIn("Teo Holm", html)  # stuck? no: Offer Sent only 6 days
        # Data issues live on the office manager's page, not here.
        self.assertNotIn("exact copy", html)

    def test_issue_counts(self):
        kinds = sorted(i.kind for i in self.issues)
        self.assertEqual(kinds.count("duplicate-removed"), 1)
        self.assertEqual(kinds.count("invalid-transition-dropped"), 2)
        self.assertEqual(kinds.count("date-missing"), 5)

    def test_issues_routed_to_right_manager(self):
        leah_text = " ".join(i.message for i in self.reports["Leah Varga"].issues)
        self.assertNotIn("Teo Holm", leah_text)  # Owen's candidate
        owen_text = " ".join(i.message for i in self.reports["Owen Price"].issues)
        self.assertIn("Teo Holm", owen_text)

    def test_specific_days(self):
        days = {(r.app.name, r.app.job_title): r.days for r in self.stuck}
        self.assertEqual(days[("Kira Ellwood", "Office Assistant")], 20)
        self.assertEqual(days[("Esme Bellamy", "Electrician")], 8)
        self.assertIsNone(days[("Cleo Fairbanks", "HVAC Technician")])

    def test_cli_writes_all_files(self):
        with tempfile.TemporaryDirectory() as out, redirect_stdout(io.StringIO()):
            self.assertEqual(main([str(SAMPLE_CSV), "--as-of", "2026-11-30", "--out-dir", out]), 0)
            names = sorted(p.name for p in Path(out).iterdir())
        self.assertEqual(names, ["data_quality_notes.html",
                                 "stuck_candidates_leah_varga.html",
                                 "stuck_candidates_owen_price.html"])


if __name__ == "__main__":
    unittest.main()
