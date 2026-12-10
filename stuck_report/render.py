"""HTML rendering.

Two kinds of page, both single self-contained files:

* ``render_report``: the hiring manager's page. It answers "who is stuck, why,
  for how long, and what do I do?" and nothing else. Their own candidates
  come first, then unassigned candidates in a separate table.
* ``render_data_quality``: the office manager's page, listing every problem
  found in the source data and how it was handled.

Every value from the CSV is HTML-escaped. Color is never the only cue: each
colored cell also says in words what it means.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
from html import escape

from .normalize import DataIssue, sort_name, stage_index
from .report import ManagerReport, UNASSIGNED_ONLY, UnassignedSummary
from .rules import EvaluationContext, StuckResult, StuckRule

UNASSIGNED_BG = "#FBD5D5"
UNASSIGNED_FG = "#8B1A1A"
UNASSIGNED_EDGE = "#C53030"


def fmt_date(d: date) -> str:
    return f"{d:%b} {d.day}, {d.year}"


def _plural(n: int, word: str, plural: str | None = None) -> str:
    return f"{n} {word if n == 1 else (plural or word + 's')}"


CSS = f"""
* {{ box-sizing:border-box; }}
body {{ margin:0; background:#fff; color:#1f2328;
  font:15px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;
  -webkit-print-color-adjust:exact; print-color-adjust:exact; }}
main {{ max-width:1000px; margin:0 auto; padding:28px 24px 40px; }}
h1 {{ margin:0; font-size:26px; }}
h2 {{ font-size:18px; margin:28px 0 8px; }}
h2 small {{ font-weight:400; color:#5b636e; font-size:14px; }}
.sub {{ color:#5b636e; margin:4px 0 20px; }}
.banner {{ background:{UNASSIGNED_BG}; color:{UNASSIGNED_FG}; border-left:6px solid {UNASSIGNED_EDGE};
  border-radius:6px; padding:12px 16px; margin-bottom:18px; }}
.key {{ display:grid; grid-template-columns:1fr 1fr; gap:6px 24px; font-size:13.5px; color:#3d4651; }}
.key span.chip {{ display:inline-block; padding:1px 8px; border-radius:4px; font-weight:600;
  margin-right:4px; }}
table {{ border-collapse:collapse; width:100%; border:1px solid #d8dde3; table-layout:fixed; }}
col.c-cand {{ width:25%; }} col.c-job {{ width:15%; }} col.c-why {{ width:22%; }}
col.c-days {{ width:12%; }} col.c-next {{ width:26%; }}
td.candidate {{ overflow-wrap:anywhere; }}
th, td {{ text-align:left; vertical-align:top; padding:9px 12px; border-bottom:1px solid #d8dde3; }}
th {{ background:#f1f3f5; font-size:13px; color:#3d4651; }}
td small {{ display:block; color:#5b636e; font-size:12.5px; }}
td.why {{ font-weight:600; }}
td.why small {{ font-weight:400; color:inherit; opacity:.85; }}
td.days {{ text-align:right; font-weight:700; white-space:nowrap; }}
td.candidate a {{ color:#1a5fb4; text-decoration:none; font-size:13.5px; }}
td.unassigned {{ background:{UNASSIGNED_BG}; color:{UNASSIGNED_FG}; }}
tr.unassigned td:first-child {{ box-shadow:inset 5px 0 0 {UNASSIGNED_EDGE}; }}
.none {{ color:#5b636e; font-style:italic; }}
.footnote, footer {{ color:#5b636e; font-size:13px; margin-top:10px; }}
footer {{ margin-top:28px; border-top:1px solid #d8dde3; padding-top:10px; }}
ul.issues li {{ margin:3px 0; }}
th button {{ all:unset; cursor:pointer; display:block; width:100%; white-space:nowrap; }}
th button:focus-visible {{ outline:2px solid #1a5fb4; outline-offset:2px; }}
th button::after {{ content:" \\2195"; color:#9aa3ad; }}
th[aria-sort="ascending"] button::after {{ content:" \\25B2"; color:#1f2328; }}
th[aria-sort="descending"] button::after {{ content:" \\25BC"; color:#1f2328; }}
th[aria-sort] {{ background:#e3e7eb; }}
.hint {{ color:#5b636e; font-size:13px; margin:6px 0 0; }}
.pager {{ display:flex; flex-wrap:wrap; gap:6px; align-items:center; justify-content:flex-end;
  margin:8px 0 0; font-size:13.5px; }}
.pager button {{ font:inherit; border:1px solid #c9d0d7; background:#fff; color:#1f2328;
  border-radius:5px; padding:3px 10px; cursor:pointer; }}
.pager button:hover:not(:disabled) {{ background:#f1f3f5; }}
.pager button:disabled {{ opacity:.4; cursor:default; }}
.pager .pos {{ color:#5b636e; margin:0 6px; }}
@media print {{ th button::after {{ content:""; }} .hint, .pager {{ display:none; }}
  tbody tr[hidden] {{ display:table-row !important; }} }}
"""

#: Sorting and paging for every ``table.sortable``.
#:
#: * Sorting always orders the WHOLE list. A cell's ``data-sort`` (if any) is its
#:   key, else its text. ``data-type="number"`` headers sort numerically, with
#:   empty values (unknown days) always last. Ties keep the original order (last
#:   name, first name), stored in ``data-i`` on each row.
#: * Paging (``data-page-size`` rows per page) shows slice X of the current
#:   order. Re-sorting keeps you on page X, which then shows the Xth page of the
#:   newly sorted list. Rows off the page are hidden, not removed, so printing
#:   (which un-hides them) and no-JavaScript viewing show every row.
SORT_SCRIPT = """
(function () {
  var collator = new Intl.Collator(undefined, {numeric: true, sensitivity: "base"});

  function setUp(table) {
    var tbody = table.tBodies[0];
    var headers = Array.prototype.slice.call(table.tHead.rows[0].cells);
    var rows = Array.prototype.slice.call(tbody.rows);   // the full list, current order
    var size = parseInt(table.dataset.pageSize, 10) || 0;
    var pages = size ? Math.max(1, Math.ceil(rows.length / size)) : 1;
    var page = 1;
    var pager = pages > 1 ? makePager() : null;

    function makePager() {
      var nav = document.createElement("nav");
      nav.className = "pager";
      nav.setAttribute("aria-label", "Pages: " + (table.getAttribute("aria-label") || "table"));
      nav.innerHTML =
        '<button type="button" data-go="first">&laquo; First</button>' +
        '<button type="button" data-go="prev">&lsaquo; Previous</button>' +
        '<span class="pos" aria-live="polite"></span>' +
        '<button type="button" data-go="next">Next &rsaquo;</button>' +
        '<button type="button" data-go="last">Last &raquo;</button>';
      nav.addEventListener("click", function (e) {
        var go = e.target.closest("button") && e.target.closest("button").dataset.go;
        if (!go) return;
        goTo({first: 1, prev: page - 1, next: page + 1, last: pages}[go]);
      });
      table.insertAdjacentElement("afterend", nav);
      return nav;
    }

    function render() {
      var first = (page - 1) * size, last = first + size;   // rows [first, last)
      rows.forEach(function (row, i) { row.hidden = size > 0 && (i < first || i >= last); });
      if (!pager) return;
      pager.querySelector(".pos").textContent = "Page " + page + " of " + pages +
        " \u00b7 rows " + (first + 1) + "\u2013" + Math.min(last, rows.length) +
        " of " + rows.length;
      pager.querySelector('[data-go="first"]').disabled = page === 1;
      pager.querySelector('[data-go="prev"]').disabled = page === 1;
      pager.querySelector('[data-go="next"]').disabled = page === pages;
      pager.querySelector('[data-go="last"]').disabled = page === pages;
    }

    function goTo(n) {
      page = Math.min(Math.max(1, n), pages);
      render();
    }

    headers.forEach(function (th, col) {
      th.querySelector("button").addEventListener("click", function () {
        var asc = th.getAttribute("aria-sort") !== "ascending";
        headers.forEach(function (h) { h.removeAttribute("aria-sort"); });
        th.setAttribute("aria-sort", asc ? "ascending" : "descending");
        var numeric = th.dataset.type === "number";
        var items = rows.map(function (row) {               // read each key once
          var cell = row.cells[col];
          var key = cell.dataset.sort !== undefined ? cell.dataset.sort : cell.textContent.trim();
          return {row: row, i: +row.dataset.i, blank: key === "", key: numeric ? +key : key};
        });
        items.sort(function (a, b) {
          var cmp;
          if (numeric && (a.blank || b.blank)) {
            cmp = a.blank - b.blank;                         // unknown last, either direction
          } else {
            cmp = numeric ? a.key - b.key : collator.compare(a.key, b.key);
            if (!asc) cmp = -cmp;
          }
          return cmp || a.i - b.i;                           // ties keep last-name order
        });
        rows = items.map(function (item) { return item.row; });
        var frag = document.createDocumentFragment();
        rows.forEach(function (row) { frag.appendChild(row); });
        tbody.appendChild(frag);
        render();                                            // same page X, new order
      });
    });

    render();
  }

  document.querySelectorAll("table.sortable").forEach(setUp);
})();
"""


def _page(title: str, body: str, extra_css: str = "", script: str = "") -> str:
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)}</title>
<style>{CSS}{extra_css}</style>
</head>
<body>
<main>
{body}
</main>{f"<script>{script}</script>" if script else ""}
</body>
</html>
"""


def _rule_css(rules: list[StuckRule]) -> str:
    return "".join(f"\n.r-{r.id} {{ background:{r.color}; color:{r.text_color}; }}" for r in rules)


# --------------------------------------------------------------------------
# Hiring manager page
# --------------------------------------------------------------------------


def _banner(u: UnassignedSummary) -> str:
    if not u.total_unassigned:
        return ""
    if len(u.fully_unassigned_jobs) == 1 and not u.other_unassigned:
        job, n = u.fully_unassigned_jobs[0]
        headline = f"No {escape(job)} application has a hiring manager ({n} in total)."
    else:
        headline = f"{_plural(u.total_unassigned, 'application has', 'applications have')} no hiring manager."
    return (f'<div class="banner"><strong>{headline}</strong> Stuck ones are listed under '
            f"<em>Unassigned candidates</em> in every hiring manager's report. "
            f"Please ask the office manager to assign a hiring manager.</div>")


def _key(report: ManagerReport) -> str:
    items = [f'<div><span class="chip r-{escape(r.id)}">{escape(r.label)}</span>'
             f'{escape(r.describe(report.ctx))}</div>' for r in report.rules]
    items.append('<div><span class="chip" style="background:%s;color:%s">Unassigned</span>'
                 'No hiring manager.</div>' % (UNASSIGNED_BG, UNASSIGNED_FG))
    return f'<div class="key">{"".join(items)}</div>'


def _row(index: int, res: StuckResult) -> str:
    app = res.app
    rule = res.primary  # one reason per row: the most specific one
    note = res.matches[0][1].note
    detail = f"Status: {escape(app.status)}" + (f"<br><b>{escape(note)}</b>" if note else "")
    last, first = sort_name(app.name)
    name_key = escape(f"{last}, {first} | {app.job_title.casefold()}")
    why_key = f"{rule.priority:04d} {stage_index(app.status):02d}"  # by reason, then stage
    days, days_key = ("Unknown*", "") if res.days is None else (str(res.days), str(res.days))
    job = escape(app.job_title)
    job_cell = (f'<td class="unassigned" data-sort="{job}">{job}<small>Unassigned</small></td>'
                if app.is_unassigned else f"<td>{job}</td>")
    return f"""
<tr data-i="{index}"{' class="unassigned"' if app.is_unassigned else ''}>
  <td class="candidate" data-sort="{name_key}">{escape(app.name)}<br><a href="mailto:{escape(app.email)}">{escape(app.email)}</a></td>
  {job_cell}
  <td class="why r-{escape(rule.id)}" data-sort="{why_key}">{escape(rule.label)}<small>{detail}</small></td>
  <td class="days" data-sort="{days_key}">{days}</td>
  <td>{escape(res.next_action)}</td>
</tr>"""


#: (heading, header attributes). The first column is the initial sort.
COLUMNS = [
    ("Candidate", ' aria-sort="ascending"'),
    ("Job", ""),
    ("Why stuck", ""),
    ("Days stuck", ' data-type="number"'),
    ("Next step", ""),
]


def _table(results: list[StuckResult], empty: str, label: str, page_size: int) -> str:
    if not results:
        return f'<p class="none">{escape(empty)}</p>'
    return f"""
<table class="sortable" data-page-size="{page_size}" aria-label="{escape(label)}">
<colgroup><col class="c-cand"><col class="c-job"><col class="c-why"><col class="c-days"><col class="c-next"></colgroup>
<thead><tr>{"".join(f'<th{attrs}><button type="button">{name}</button></th>' for name, attrs in COLUMNS)}</tr></thead>
<tbody>{"".join(_row(i, r) for i, r in enumerate(results))}
</tbody>
</table>"""


#: Rows per page in each table. 0 turns paging off.
DEFAULT_PAGE_SIZE = 25


def render_report(report: ManagerReport, generated_at: datetime | None = None,
                  page_size: int = DEFAULT_PAGE_SIZE) -> str:
    generated_at = generated_at or datetime.now()
    own, shared = report.own_results, report.unassigned_results
    only_unassigned = report.manager == UNASSIGNED_ONLY

    parts = [
        f"<h1>Stuck candidates: {escape(report.manager)}</h1>",
        f'<p class="sub">As of {fmt_date(report.ctx.as_of)} · '
        f"{_plural(len(report.results), 'candidate needs', 'candidates need')} a next step</p>",
        _banner(report.unassigned),
        _key(report),
        '<p class="hint">Click a column heading to sort; click again to reverse.'
        + (f" Long lists are shown {page_size} per page." if page_size else "") + "</p>",
    ]
    if not only_unassigned:
        parts.append(f"<h2>Your candidates ({len(own)})</h2>")
        parts.append(_table(own, "None of your candidates are stuck.",
                            "Your candidates", page_size))
    if report.unassigned.total_unassigned:
        parts.append(f"<h2>Unassigned candidates ({len(shared)}) "
                     f"<small>shown to every hiring manager</small></h2>")
        parts.append(_table(shared, "No unassigned candidates are stuck.",
                            "Unassigned candidates", page_size))
    if any(r.days is None for r in report.results):
        parts.append('<p class="footnote">* The status date is missing in the source data, '
                     "so we can't tell how long this candidate has been waiting.</p>")
    parts.append(f"<footer>Days stuck = days since the status last changed. "
                 f"Generated {generated_at:%Y-%m-%d %H:%M} from {escape(report.source_name)}.</footer>")
    return _page(f"Stuck candidates: {report.manager}", "\n".join(parts),
                 _rule_css(report.rules), SORT_SCRIPT)


# --------------------------------------------------------------------------
# Office manager's data-quality page
# --------------------------------------------------------------------------

#: How each data-issue kind is presented, in display order.
ISSUE_SECTIONS: list[tuple[str, str]] = [
    ("encoding", "File encoding"),
    ("row-malformed", "Malformed rows"),
    ("manager-spelling", "Hiring manager spelled different ways"),
    ("invalid-transition-dropped", "Rows dropped as bad data (\"New Candidate\" after a later stage)"),
    ("conflict-unverified", "Conflicting rows that need checking"),
    ("manager-conflict", "Conflicting hiring managers"),
    ("manager-filled", "Hiring manager filled in from another row"),
    ("status-unrecognized", "Unrecognized statuses (row skipped)"),
    ("row-incomplete", "Incomplete rows (skipped)"),
    ("date-unparseable", "Unreadable dates"),
    ("date-missing", "Missing status dates"),
    ("duplicate-removed", "Exact duplicates removed"),
    ("history-collapsed", "Several rows for one application (latest used)"),
    ("score-before-assessment", "Score recorded before the assessment was completed"),
    ("score-unparseable", "Unreadable assessment scores"),
    ("score-missing", "Missing assessment scores"),
]


def render_data_quality(issues: list[DataIssue], unassigned: UnassignedSummary,
                        source_name: str, ctx: EvaluationContext,
                        generated_at: datetime | None = None) -> str:
    generated_at = generated_at or datetime.now()
    by_kind: dict[str, list[DataIssue]] = defaultdict(list)
    for issue in issues:
        by_kind[issue.kind].append(issue)
    known = {k for k, _ in ISSUE_SECTIONS}
    sections = [(k, t) for k, t in ISSUE_SECTIONS if k in by_kind]
    sections += [(k, k.replace("-", " ").capitalize()) for k in by_kind if k not in known]

    parts = [
        "<h1>Data quality notes</h1>",
        f'<p class="sub">For the office manager · {escape(source_name)} · '
        f"{_plural(len(issues), 'issue')} handled automatically</p>",
    ]
    if unassigned.fully_unassigned_jobs:
        jobs = ", ".join(f"{escape(j)} ({n})" for j, n in unassigned.fully_unassigned_jobs)
        parts.append(f'<div class="banner"><strong>No hiring manager for: {jobs}.</strong> '
                     "These applications appear in every hiring manager's report until "
                     "a hiring manager is assigned.</div>")
    for kind, title in sections:
        items = "".join(f"<li>{escape(i.message)}</li>" for i in by_kind[kind])
        parts.append(f'<h2>{escape(title)} ({len(by_kind[kind])})</h2><ul class="issues">{items}</ul>')
    if not issues:
        parts.append('<p class="none">No problems found.</p>')
    parts.append(f"<footer>Generated {generated_at:%Y-%m-%d %H:%M}. "
                 f"Report date: {fmt_date(ctx.as_of)}.</footer>")
    return _page("Data quality notes", "\n".join(parts))
