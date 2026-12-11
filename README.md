# Stuck-candidate reports

Reads an applicant-tracking CSV and writes simple HTML pages:

* **`stuck_candidates_<manager>.html`**, one per hiring manager. The page has two
  tables, *Your candidates* and *Unassigned candidates*. Unassigned candidates
  appear on every manager's page. Each row shows the candidate, the job, one
  color-coded reason, days stuck, and the next step.
* **`data_quality_notes.html`**, for the office manager. It lists problems found
  in the source data and how each one was handled.

Requires only the Python standard library. Tested on Python 3.15.

```bash
python3 -m stuck_report --as-of 2026-11-30           # reads applicants.csv, writes output/
python3 -m stuck_report data.csv --out-dir reports   # counts days from today
python3 -m stuck_report --hiring-managers "Leah Varga","Owen Price"  # only these two
python3 -m stuck_report --hiring-managers "Leah Varga" --stdout | ...  # one report, no files
python3 -m unittest discover -s tests -t .           # run the tests
```

With `-` as the source, the CSV data itself is read from standard input, so
another program can send rows straight in, with no file:

```bash
python3 -m stuck_report - --hiring-managers "Leah Varga" --stdout <<'EOF'
Candidate Name,Email,Job Title,Hiring Manager,Status,Status Date,Assessment Score
Al Bo,al@example.com,Plumber,Leah Varga,Assessment Completed,2026-11-20,80
EOF
```

| Option | Default | Meaning |
|---|---|---|
| `csv` | `applicants.csv` | Source CSV file, or `-` to read the CSV data from standard input (use `./-` for a file named `-`) |
| `--as-of YYYY-MM-DD` | today | Date to count days stuck from |
| `--hiring-managers NAMES` | all | Only these managers, comma-separated. Case and spacing are ignored. An unknown name is an error that lists the valid ones |
| `--out-dir` | `output` | Where the pages are written |
| `--stdout` | off | Write the report to standard output instead of files. Needs `--hiring-managers` with exactly one name. Only HTML goes to stdout; the summary goes to stderr, and no files are written |
| `--stale-days N` | 7 | Rule (c): stuck after **more than** N days without a change |
| `--grace-days N` | 1 | Rules (a), (b): stuck after **more than** N days waiting |
| `--page-size N` | 25 | Rows per page; `0` turns paging off |

## What counts as stuck

| | Reason | When |
|---|---|---|
| (a) | Assessment done, no follow-up | *Assessment Completed* for longer than the grace period |
| (b) | Interview not scheduled | *Interview Requested* for longer than the grace period |
| (c) | No update in over a week | Any status except *Rejected*, unchanged for longer than `stale-days` |
| (d) | Status may be out of date | *New Candidate* or *Send Assessment* with a score on file (no waiting period) |

* When several reasons apply, a row shows one: (d) first, then (a) or (b), then (c).
* **Days stuck** = days since the status last changed. If there's no status date,
  the row is still listed, with *Unknown* days.
* **Offer Sent** can be stuck, because there is no *Offer Accepted* status. The next
  step asks the manager to tell the office manager when a candidate is done.

## Using the pages

Rows start in last-name order. Click a column heading to sort, and click again to
reverse. Lists longer than one page get First / Previous / Next / Last buttons.
Page X always shows the Xth page of the current sort order, including right after
the sort changes. Printing, or opening the page without JavaScript, shows every row.

## How messy data is handled

* **An application** is one (name, email, job title). One person applying for two
  jobs gives two applications.
* **Formats:** status case is ignored. Dates may be `2026-11-17`, `17 Nov 2026` or
  `11/17/2026`, and slash dates are month first.
* **Duplicates:** exact copies are removed. If an application has several rows, the
  latest by date is its current status.
* **"New Candidate"** can only be an application's first status, or follow
  *Rejected*. A later *New Candidate* row is dropped as bad data.
* **No hiring manager:** if every application for a job lacks a manager, each page
  opens with a banner asking for that to be fixed. Spelling variants of a manager's
  name (`Leah Varga`, `leah varga`, `Leah-Varga`) are merged into one manager.
* **Scores** are unreliable in the source, so no rule uses them except (d).

## Bad input

| Input | Result |
|---|---|
| Missing file, a folder, empty file, missing columns, unreadable CSV | `error:` message, nothing written, exit code 2 |
| Header only, or no usable rows | `warning:`, only the data-quality page is written, exit code 1 |
| Headers in another case or order, with extra spaces or extra columns | Accepted |
| Not UTF-8 (e.g. an Excel export) | Read as Windows-1252 and noted |
| Rows with too few or too many values, or a stray quote mark | Used where possible and noted, with the line number |
| Blank rows, including `,,,,,,` | Skipped |
| Scores that aren't numbers | Ignored and noted |

Exit code 0 means the reports were written. The program handles 100,000 rows in a
few seconds. Old pages aren't deleted, so clear the output folder between runs
if hiring managers change.

## For developers

```
stuck_report/
  normalize.py  read the CSV: encoding, headers, row checks, dates, statuses,
                manager names; pipeline constants
  dedupe.py     rows -> one Application per (name, email, job)
  rules.py      the stuck rules, thresholds, next steps
  report.py     which applications go on each manager's page
  render.py     HTML for the manager pages and the data-quality page
  cli.py        command-line options; run() ties it all together
tests/test_stuck_report.py   unit and end-to-end tests
tests/test_browser.py        sorting and paging in headless Chrome (skipped without Chrome)
tests/data/sample_applicants.csv   the sample data with invented names, used by the tests
```

**Adding a rule:** write one decorated function in `stuck_report/rules.py`. The
module docstring has a complete example. The color key and "Why stuck" cells pick
the rule up automatically. A pipeline change, such as adding *Offer Accepted*, goes
in `PIPELINE` and `TERMINAL_STATUSES` in `normalize.py`.
