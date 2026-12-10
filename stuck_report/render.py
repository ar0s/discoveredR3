"""Render a ``ManagerReport`` as a single self-contained HTML page.

No external assets: styles are inline, so the file can be emailed or opened
from disk. Every value from the CSV is HTML-escaped. Color is never the only
cue: each colored cell also carries a text label.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
from html import escape

from .normalize import DataIssue, OFFER_SENT
from .report import ManagerReport, UNASSIGNED_ONLY
from .rules import StuckResult, StuckRule

UNASSIGNED_BG = "#FBD5D5"
UNASSIGNED_FG = "#8B1A1A"
WARN_BG = "#FFF3C4"
WARN_FG = "#6B5200"

#: How each data-issue kind is presented, in display order.
ISSUE_SECTIONS: list[tuple[str, str, str]] = [
    ("invalid-transition-dropped", "Rows dropped as bad data",
     "A \"New Candidate\" row can only be an application's first status, or follow a "
     "rejection. These rows broke that rule and were ignored."),
    ("conflict-unverified", "Conflicting rows that need checking", ""),
    ("manager-conflict", "Conflicting hiring managers", ""),
    ("manager-filled", "Hiring manager filled in from another row", ""),
    ("status-unrecognized", "Unrecognized statuses", ""),
    ("row-incomplete", "Incomplete rows", ""),
    ("date-unparseable", "Unreadable dates", ""),
    ("date-missing", "Missing status dates",
     "Days stuck can't be worked out for these. They are still listed if their status "
     "suggests they may be stuck."),
    ("duplicate-removed", "Exact duplicates removed", ""),
    ("history-collapsed", "Several rows for one application",
     "The latest row is used as the current status."),
    ("score-ignored", "Scores ignored",
     "These rows have an assessment score although the candidate hasn't finished the "
     "assessment. The score column may not line up with the other columns, so "
     "scores are never used to decide whether someone is stuck."),
    ("score-missing", "Missing assessment scores",
     "These candidates are past the assessment, but no score is recorded."),
]


def fmt_date(d: date | None) -> str:
    return f"{d:%b} {d.day}, {d.year}" if d else "no date"


def _plural(n: int, word: str, plural: str | None = None) -> str:
    return f"{n} {word if n == 1 else (plural or word + 's')}"


# --------------------------------------------------------------------------
# Styles
# --------------------------------------------------------------------------

BASE_CSS = f"""
:root {{ --ink:#1f2328; --muted:#5b636e; --line:#d8dde3; --bg:#f6f7f9; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; background:var(--bg); color:var(--ink);
  font:15px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;
  -webkit-print-color-adjust:exact; print-color-adjust:exact; }}
main {{ max-width:1280px; margin:0 auto; padding:28px 24px 48px; }}
h1 {{ margin:0 0 4px; font-size:26px; }}
h2 {{ font-size:18px; margin:0 0 8px; }}
.sub {{ color:var(--muted); margin:0 0 20px; }}
.sub strong {{ color:var(--ink); }}
.alert {{ border-radius:8px; padding:14px 18px; margin:0 0 14px; border-left:6px solid; }}
.alert p {{ margin:4px 0 0; }}
.alert-danger {{ background:{UNASSIGNED_BG}; border-color:#C53030; color:{UNASSIGNED_FG}; }}
.alert-info {{ background:#E8F1FB; border-color:#2B6CB0; color:#1A4071; }}
.cards {{ display:flex; flex-wrap:wrap; gap:10px; margin:18px 0; }}
.card {{ background:#fff; border:1px solid var(--line); border-radius:8px; padding:10px 14px;
  min-width:150px; }}
.card .n {{ font-size:24px; font-weight:700; display:block; }}
.card .l {{ font-size:13px; color:var(--muted); }}
.card.swatch {{ border-left-width:6px; }}
.legend {{ background:#fff; border:1px solid var(--line); border-radius:8px; padding:12px 16px;
  margin:0 0 18px; }}
.legend ul {{ list-style:none; margin:6px 0 0; padding:0; }}
.legend li {{ margin:6px 0; }}
.legend .thresholds {{ color:var(--muted); font-size:13px; margin-top:8px; }}
.table-wrap {{ overflow-x:auto; background:#fff; border:1px solid var(--line); border-radius:8px; }}
table {{ border-collapse:collapse; width:100%; }}
th, td {{ text-align:left; vertical-align:top; padding:10px 12px; border-bottom:1px solid var(--line); }}
th {{ background:#eef1f4; font-size:13px; text-transform:uppercase; letter-spacing:.03em;
  color:#3d4651; position:sticky; top:0; }}
tbody tr:last-child td {{ border-bottom:none; }}
td.name {{ font-weight:600; white-space:nowrap; }}
td.email a {{ color:#1a5fb4; text-decoration:none; }}
td.email a:hover {{ text-decoration:underline; }}
td.status small, td .note {{ display:block; color:var(--muted); font-size:12.5px; }}
td .note {{ margin-top:4px; font-style:italic; color:inherit; opacity:.9; }}
td.days {{ text-align:right; font-weight:700; font-size:18px; white-space:nowrap; }}
td.days small {{ display:block; font-weight:400; font-size:12px; color:var(--muted); }}
td.days.unknown {{ background:{WARN_BG}; color:{WARN_FG}; font-size:14px; }}
td.manager.unassigned {{ background:{UNASSIGNED_BG}; color:{UNASSIGNED_FG}; font-weight:700; }}
td.manager.unassigned small {{ display:block; font-weight:400; }}
tr.row-unassigned td:first-child {{ box-shadow:inset 6px 0 0 #C53030; }}
.badge {{ display:inline-block; border-radius:999px; padding:2px 10px; margin:0 4px 4px 0;
  font-size:12.5px; font-weight:600; border:1px solid rgba(0,0,0,.12); background:#fff; }}
.tag-unassigned {{ background:{UNASSIGNED_BG}; color:{UNASSIGNED_FG}; border-color:#C53030; }}
.flag {{ display:inline-block; margin-top:4px; padding:1px 6px; border-radius:4px; font-size:12px;
  background:{WARN_BG}; color:{WARN_FG}; }}
details {{ background:#fff; border:1px solid var(--line); border-radius:8px; padding:12px 16px;
  margin-top:22px; }}
summary {{ cursor:pointer; font-weight:600; }}
details h3 {{ font-size:15px; margin:16px 0 4px; }}
details p.why {{ margin:0 0 4px; color:var(--muted); font-size:13.5px; }}
details ul {{ margin:4px 0 0; padding-left:20px; }}
.empty {{ padding:28px; text-align:center; color:var(--muted); }}
footer {{ margin-top:24px; color:var(--muted); font-size:12.5px; }}
@media print {{ body {{ background:#fff; }} main {{ padding:0; }} th {{ position:static; }}
  details {{ display:block; }} }}
"""


def rule_css(rules: list[StuckRule]) -> str:
    return "\n".join(
        f".r-{r.id} {{ background:{r.color}; color:{r.text_color}; }}" for r in rules
    )


# --------------------------------------------------------------------------
# Page sections
# --------------------------------------------------------------------------


def _badge(rule: StuckRule) -> str:
    return (f'<span class="badge r-{escape(rule.id)}">'
            f'({escape(rule.code)}) {escape(rule.label)}</span>')


def _unassigned_alert(report: ManagerReport) -> str:
    u = report.unassigned
    if not u.total_unassigned:
        return ""
    jobs = u.fully_unassigned_jobs
    if len(jobs) == 1:
        job, n = jobs[0]
        title = f"Action needed: {escape(job)} applications have no hiring manager"
        lead = (f"None of the {_plural(n, escape(job) + ' application')} in "
                f"{escape(report.source_name)} has a hiring manager.")
    elif jobs:
        title = "Action needed: some jobs have no hiring manager"
        lead = ("These jobs have no hiring manager on any application: "
                + ", ".join(f"<strong>{escape(j)}</strong> ({n})" for j, n in jobs) + ".")
    else:
        title = "Action needed: some applications have no hiring manager"
        lead = ""
    extra = ""
    if u.other_unassigned:
        extra = (f" In addition, {_plural(u.other_unassigned, 'application')} in other "
                 f"jobs {'has' if u.other_unassigned == 1 else 'have'} no hiring manager.")
    return f"""
<section class="alert alert-danger" role="alert">
  <h2>{title}</h2>
  <p>{lead}{extra} Unassigned applications appear in <strong>every</strong> hiring
  manager's report and are marked <span class="badge tag-unassigned">Unassigned</span>.
  {_plural(u.stuck_unassigned, 'of them is', 'of them are')} stuck.</p>
  <p>Please work with the office manager to assign a hiring manager in the source data.</p>
</section>"""


def _offer_note(report: ManagerReport) -> str:
    if not any(r.app.status == OFFER_SENT for r in report.results):
        return ""
    return """
<section class="alert alert-info">
  <h2>About candidates with "Offer Sent"</h2>
  <p>The pipeline has no "Offer Accepted" or "Hired" status, so an offer that hasn't
  changed in more than a week is listed as stuck. If a candidate has already accepted or
  declined, please tell the office manager so the application can be closed out.</p>
</section>"""


def _cards(report: ManagerReport) -> str:
    cards = [
        f'<div class="card"><span class="n">{len(report.results)}</span>'
        f'<span class="l">stuck applications</span></div>',
        f'<div class="card"><span class="n">{report.own_count}</span>'
        f'<span class="l">assigned to {escape(report.manager)}</span></div>',
        f'<div class="card swatch" style="border-left-color:#C53030">'
        f'<span class="n">{report.unassigned_count}</span>'
        f'<span class="l">unassigned (shared)</span></div>',
    ]
    for rule in report.rules:
        cards.append(
            f'<div class="card swatch" style="border-left-color:{rule.text_color}">'
            f'<span class="n">{report.count_for_rule(rule)}</span>'
            f'<span class="l">({escape(rule.code)}) {escape(rule.label)}</span></div>'
        )
    if report.unknown_days_count:
        cards.append(
            f'<div class="card swatch" style="border-left-color:{WARN_FG}">'
            f'<span class="n">{report.unknown_days_count}</span>'
            f'<span class="l">missing status date</span></div>'
        )
    return f'<div class="cards">{"".join(cards)}</div>'


def _legend(report: ManagerReport) -> str:
    ctx = report.ctx
    items = "".join(f"<li>{_badge(r)} {escape(r.description)}</li>" for r in report.rules)
    return f"""
<section class="legend">
  <h2>Why a candidate is listed</h2>
  <ul>{items}
    <li><span class="badge tag-unassigned">Unassigned</span> The application has no hiring
    manager. It is shared across all reports.</li>
  </ul>
  <div class="thresholds">Grace period for (a) and (b): more than {_plural(ctx.grace_days, 'day')}.
  "Over a week" for (c): more than {_plural(ctx.stale_days, 'day')}.
  Days stuck = days in the current status as of {fmt_date(ctx.as_of)}.
  When several reasons apply, the most specific one sets the cell color and the
  suggested action.</div>
</section>"""


def _row(res: StuckResult) -> str:
    app = res.app
    primary = res.primary
    badges = "".join(_badge(rule) for rule, _ in res.matches)
    unique_notes = dict.fromkeys(m.note for _, m in res.matches if m.note)
    notes = "".join(f'<span class="note">{escape(n)}</span>' for n in unique_notes)
    if app.is_unassigned:
        manager_cell = ('<td class="manager unassigned">Unassigned'
                        '<small>no hiring manager</small></td>')
    else:
        manager_cell = f'<td class="manager">{escape(app.hiring_manager)}</td>'
    if res.days is None:
        days_cell = '<td class="days unknown">Unknown<small>date missing</small></td>'
    else:
        days_cell = f'<td class="days">{res.days}<small>{"day" if res.days == 1 else "days"}</small></td>'
    flags = "".join(f'<span class="flag">{escape(f)}</span>' for f in app.flags)
    since = f"<small>since {fmt_date(app.status_date)}</small>" if app.status_date else ""
    row_class = ' class="row-unassigned"' if app.is_unassigned else ""
    return f"""
    <tr{row_class}>
      <td class="name">{escape(app.name)}</td>
      <td class="email"><a href="mailto:{escape(app.email)}">{escape(app.email)}</a></td>
      <td>{escape(app.job_title)}</td>
      {manager_cell}
      <td class="status">{escape(app.status)}{since}{flags}</td>
      <td class="why r-{escape(primary.id)}">{badges}{notes}</td>
      {days_cell}
      <td class="action">{escape(res.next_action)}</td>
    </tr>"""


def _table(report: ManagerReport) -> str:
    if not report.results:
        return '<div class="table-wrap"><div class="empty">No stuck candidates. Nice work.</div></div>'
    rows = "".join(_row(r) for r in report.results)
    return f"""
<div class="table-wrap">
<table>
  <thead><tr>
    <th>Candidate</th><th>Email</th><th>Job</th><th>Hiring manager</th>
    <th>Current status</th><th>Why stuck</th><th>Days stuck</th><th>Suggested next action</th>
  </tr></thead>
  <tbody>{rows}
  </tbody>
</table>
</div>"""


def _issues(issues: list[DataIssue]) -> str:
    if not issues:
        return ""
    by_kind: dict[str, list[DataIssue]] = defaultdict(list)
    for issue in issues:
        by_kind[issue.kind].append(issue)
    known = [k for k, _, _ in ISSUE_SECTIONS]
    sections = [(k, t, w) for k, t, w in ISSUE_SECTIONS if k in by_kind]
    sections += [(k, k.replace("-", " ").capitalize(), "") for k in by_kind if k not in known]
    parts = []
    for kind, title, why in sections:
        items = "".join(f"<li>{escape(i.message)}</li>" for i in by_kind[kind])
        why_html = f'<p class="why">{escape(why)}</p>' if why else ""
        parts.append(f"<h3>{escape(title)} ({len(by_kind[kind])})</h3>{why_html}<ul>{items}</ul>")
    return f"""
<details>
  <summary>Data quality notes ({len(issues)}). These problems in the source data were
  handled automatically. Please help get them fixed upstream.</summary>
  {"".join(parts)}
</details>"""


# --------------------------------------------------------------------------
# Page
# --------------------------------------------------------------------------


def render_report(report: ManagerReport, generated_at: datetime | None = None) -> str:
    generated_at = generated_at or datetime.now()
    who = ("applications with no hiring manager" if report.manager == UNASSIGNED_ONLY
           else f"<strong>{escape(report.manager)}</strong>")
    title = f"Stuck candidates: {report.manager}"
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)}</title>
<style>{BASE_CSS}
{rule_css(report.rules)}
</style>
</head>
<body>
<main>
  <h1>Stuck candidates</h1>
  <p class="sub">For {who} · as of <strong>{fmt_date(report.ctx.as_of)}</strong>
  · source: {escape(report.source_name)}</p>
  {_unassigned_alert(report)}
  {_offer_note(report)}
  {_cards(report)}
  {_legend(report)}
  {_table(report)}
  {_issues(report.issues)}
  <footer>Generated {generated_at:%Y-%m-%d %H:%M} from {escape(report.source_name)}.
  As of {report.ctx.as_of.isoformat()}. Rules: {", ".join(escape(r.code) for r in report.rules)}.</footer>
</main>
</body>
</html>
"""
