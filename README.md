# Stuck-candidate reports

Builds simple HTML pages from `applicants.csv`:

* **`stuck_candidates_<manager>.html`**, one per hiring manager. Each has two
  tables: *Your candidates* and *Unassigned candidates*. Unassigned candidates are
  repeated in every manager's page on purpose. Each row gives the candidate, job,
  one color-coded reason, days stuck, and the next step. A red banner at the top
  points out jobs with no hiring manager.
* **`data_quality_notes.html`**, for the office manager. It lists every problem
  found in the source data (duplicates, dropped rows, missing dates, odd scores)
  and how each was handled. Hiring managers don't see this page.

Python 3.10+ only, no dependencies.

```bash
python3 -m stuck_report --as-of 2026-11-30          # reads applicants.csv, writes output/
python3 -m stuck_report data.csv --out-dir reports  # as of today
python3 -m unittest discover -s tests -t .          # run the tests
```

| Option | Default | Meaning |
|---|---|---|
| `csv` | `applicants.csv` | Source file |
| `--as-of YYYY-MM-DD` | today | Date used to count days stuck |
| `--out-dir` | `output` | Where the HTML files go |
| `--stale-days N` | 7 | Rule (c) applies after **more than** N days without change |
| `--grace-days N` | 1 | Rules (a)/(b) apply after **more than** N days waiting |
| `--page-size N` | 25 | Rows per page in each table; `0` turns paging off |

## What counts as stuck

| Code | Rule | Applies when |
|---|---|---|
| (a) | Assessment done, no follow-up | Status is *Assessment Completed* for more than the grace period |
| (b) | Interview not scheduled | Status is *Interview Requested* for more than the grace period |
| (c) | No update in over a week | Any status except *Rejected*, unchanged for more than `stale-days` |
| (d) | Status may be out of date | Status is *New Candidate* or *Send Assessment* but a score is recorded. No waiting period. |

* When an application matches several rules, the page shows one reason: (d) first,
  then (a) or (b), then (c). That reason sets the cell color and the next step.
* For (d), the score is shown under the status ("Score on file: 72"). The next step
  asks the manager to confirm whether the assessment was done, then either fix the
  status or have the score removed. This is the only place a score appears on the
  managers' pages.
* **Days stuck** = days in the current status as of `--as-of`.
* **Offer Sent counts as stuck.** There is no *Offer Accepted* or *Hired* status, so
  the next step asks the manager to tell the office manager when a candidate is done.
* **Missing status date:** the application is still checked. Days show as
  *Unknown\**, with a footnote.
* **Row order:** last name, then first name, then job title. The last name is
  the last word of *Candidate Name*.
* **Sortable columns:** click a heading to sort that table, and click again to
  reverse. *Days stuck* sorts as a number, and *Unknown* always goes to the bottom.
  *Why stuck* groups rows by reason. Ties keep the name order.
* **Paging:** tables longer than 25 rows get First / Previous / Next / Last buttons
  and "Page X of N · rows a–b of total". Sorting always orders the whole list, and
  page X shows the Xth slice of that order. Changing the sort keeps you on page X,
  which then shows the Xth page of the newly sorted list. Printing shows every row.
  Without JavaScript, every row shows in name order.

## How the messy data is handled

All of this happens before the rules run, and each change is listed in the
office manager's **`data_quality_notes.html`**.

* **Statuses** are matched regardless of case and written one way (`New candidate`
  becomes `New Candidate`).
* **Dates:** `2026-11-17`, `17 Nov 2026` and `11/17/2026` all work. Slash dates
  are **month first**.
* **An application** is one (name, email, job title). The same person applying for
  two jobs gives two applications.
* **Exact duplicate rows** are removed.
* **New Candidate** can only be an application's first status, or follow
  *Rejected* (a re-application). A later *New Candidate* row is dropped as bad
  data. This applies to Rafa Ellwood/Plumber and Teo Holm/HVAC.
* **Several valid rows:** the latest by date is the current status. Ties go to the
  further pipeline stage.
* **Hiring manager:** a blank manager means unassigned. If another row of the same
  application names a manager, that name is used.
* **Unassigned jobs:** if every application for a job lacks a manager (today, all
  10 *Electrician* applications), each report opens with a red banner asking for it
  to be fixed in the source data.
* **Assessment scores** are not trusted as proof that the assessment was done.
  A score on a *New Candidate* or *Send Assessment* row is a contradiction: either
  the status is out of date or the score is wrong. Rule (d) asks the hiring manager
  to resolve it, and the office manager's page lists every case. I checked whether
  an earlier sort had moved the score column out of line, and none of 2,340 sort
  orders fixes it. No reordering could: there are 11 blank scores but 14
  pre-assessment rows. So many of these flags may turn out to be wrong scores.

## Bad input and large files

| Input | What happens |
|---|---|
| Missing file, a folder, empty or whitespace-only file, wrong columns | One-line `error:` message, nothing written, exit code **2** |
| Header only, or no usable rows | `warning:` message; only `data_quality_notes.html` is written; exit code **1** |
| Output folder can't be written | `error:` message, exit code **2** |
| Headers in another case, with extra spaces, in another order, or extra columns | Accepted |
| Not UTF-8 (e.g. an Excel export) | Read as Windows-1252 and noted on the data-quality page |
| Rows with too few or too many values | Used (missing values treated as blank) and noted |
| An unmatched quote mark | The merged lines are noted. If it swallows a large part of the file, it's an `error:` that names the line to check |
| Blank rows, including `,,,,,,` | Skipped |
| Scores like `abc`, `inf` or `nan` | Ignored and noted |
| `Leah Varga` / `leah varga` / `Leah-Varga` | Treated as one hiring manager (the most common spelling) and noted, so no report overwrites another |

Exit code **0** means the reports were written.

**Size.** The whole file is held in memory, and time grows in proportion to its
size. On the test machine, 10,000 rows took 0.7 s and 36 MB; 100,000 rows took
5 s and 210 MB. In the browser, paging means only 25 rows are laid out at a time,
so even a single manager with 12,000 stuck rows sorts in about 0.1 s per click.
The page file itself grows with the data, about 0.4 KB per row.

**Old output files** are not removed. If a manager disappears from the data, their
old page stays in the output folder, so clear the folder between runs.

## Code layout

```
stuck_report/
  normalize.py  CSV -> Record: parse dates and statuses, pipeline constants
  dedupe.py     Records -> Application: duplicates, bad transitions, current status
  rules.py      the stuck rules, thresholds (EvaluationContext), next actions
  report.py     which rows and notes go into each manager's report
  render.py     HTML: manager pages + the data-quality page (self-contained, escaped)
  cli.py        command-line options and the full pipeline (run())
tests/test_stuck_report.py   unit and end-to-end tests
tests/test_browser.py        sorting + paging driven in headless Chrome (skipped if absent)
```

### Adding a stuck rule

Add a function to `stuck_report/rules.py`:

```python
@stuck_rule(
    id="offer-no-response",
    code="d",
    label="Offer unanswered",
    description="Offer unanswered after 6+ days.",  # {grace}/{stale} placeholders work too
    color="#E0F2E9", text_color="#1D5C3A",
    priority=30,                                   # lower = more specific
    action=lambda app: "Call the candidate about the offer.",  # optional
)
def offer_no_response(app, ctx):
    if app.status != OFFER_SENT:
        return None
    return _waiting_longer_than(app, ctx, 5)       # or Match() / Match("note")
```

The color key, cell colors and row ordering pick it up automatically. Suggested next actions per status are in `NEXT_ACTIONS`. A
pipeline change, such as adding *Offer Accepted*, goes in `PIPELINE` /
`TERMINAL_STATUSES` in `normalize.py`.
