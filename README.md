# Stuck-candidate reports

Builds one HTML page per hiring manager, listing that manager's **stuck candidates**
plus every **unassigned** stuck candidate. Unassigned candidates are repeated in
every report on purpose.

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
| `--out-dir` | `output` | Where the HTML files go (`stuck_candidates_<manager>.html`) |
| `--stale-days N` | 7 | Rule (c) applies after **more than** N days without change |
| `--grace-days N` | 1 | Rules (a)/(b) apply after **more than** N days waiting |

## What counts as stuck

| Code | Rule | Applies when |
|---|---|---|
| (a) | Assessment done, no follow-up | Status is *Assessment Completed* for more than the grace period |
| (b) | Interview requested, not scheduled | Status is *Interview Requested* for more than the grace period |
| (c) | No change in over a week | Any status except *Rejected*, unchanged for more than `stale-days` |

* An application can match several rules. Every match is shown as a badge. The most
  specific one, (a) or (b) before (c), sets the cell color and the suggested action.
* **Days stuck** = days in the current status as of `--as-of`.
* **Offer Sent counts as stuck.** There is no *Offer Accepted* or *Hired* status, so
  the report says so and asks managers to tell the office manager when a candidate
  is done.
* **Missing status date:** the application is still checked. Days show as
  *Unknown* with a "please verify" flag, and those rows sort to the top.

## How the messy data is handled

All of this happens before the rules run, and each change is listed in the
report's **Data quality notes** section.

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
* **Assessment scores** are not used to decide who is stuck. Scores on
  *New Candidate* or *Send Assessment* rows are ignored and listed. I checked
  whether an earlier sort had moved the score column out of line, and none of
  2,340 sort orders fixes it. No reordering could: there are 11 blank scores but
  14 pre-assessment rows. The status is treated as the truth.

## Code layout

```
stuck_report/
  normalize.py  CSV -> Record: parse dates and statuses, pipeline constants
  dedupe.py     Records -> Application: duplicates, bad transitions, current status
  rules.py      the stuck rules, thresholds (EvaluationContext), next actions
  report.py     which rows and notes go into each manager's report
  render.py     HTML (self-contained, all values escaped, prints in color)
  cli.py        command-line options and the full pipeline (run())
tests/test_stuck_report.py
```

### Adding a stuck rule

Add a function to `stuck_report/rules.py`:

```python
@stuck_rule(
    id="offer-no-response",
    code="d",
    label="Offer unanswered",
    description="An offer has gone unanswered for more than 5 days.",
    color="#E0F2E9", text_color="#1D5C3A",
    priority=30,                                   # lower = more specific
    action=lambda app: "Call the candidate about the offer.",  # optional
)
def offer_no_response(app, ctx):
    if app.status != OFFER_SENT:
        return None
    return _waiting_longer_than(app, ctx, 5)       # or Match() / Match("note")
```

The legend, badges, summary cards, colors and row ordering pick it up
automatically. Suggested next actions per status are in `NEXT_ACTIONS`. A
pipeline change, such as adding *Offer Accepted*, goes in `PIPELINE` /
`TERMINAL_STATUSES` in `normalize.py`.
