"""Browser tests for sorting + paging. They drive the real page in headless Chrome.

Skipped when no Chrome/Chromium is installed. Run with: python3 -m unittest -v
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import unittest
from datetime import date, timedelta
from html import unescape
from pathlib import Path

from stuck_report.dedupe import build_applications
from stuck_report.normalize import load_records
from stuck_report.render import render_report
from stuck_report.report import build_reports
from stuck_report.rules import EvaluationContext, find_stuck

CHROME = next((shutil.which(c) for c in ("google-chrome", "chromium", "chromium-browser",
                                          "google-chrome-stable") if shutil.which(c)), None)
AS_OF = date(2026, 11, 30)
CTX = EvaluationContext(as_of=AS_OF)
HEADER = "Candidate Name,Email,Job Title,Hiring Manager,Status,Status Date,Assessment Score"


def make_csv(own: int, unassigned: int) -> Path:
    """`own` stuck rows for Leah Varga (with tied and unknown days) + `unassigned` Electricians."""
    lines = [HEADER]
    for i in range(own):
        status = "Assessment Completed" if i % 3 == 0 else "Send Assessment"
        when = "" if i % 11 == 5 else (AS_OF - timedelta(days=10 + (i * 7) % 23)).isoformat()
        lines.append(f"First{i:02d} Last{(i * 37) % own:02d},p{i}@x.com,Office Assistant,"
                     f"Leah Varga,{status},{when},")
    for i in range(unassigned):
        lines.append(f"Elle{i} Volt,e{i}@x.com,Electrician,,Send Assessment,2026-11-01,")
    tmp = tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False)
    with tmp:
        tmp.write("\n".join(lines) + "\n")
    return Path(tmp.name)


def build_page(own: int, unassigned: int, page_size: int = 25):
    records, issues = load_records(make_csv(own, unassigned))
    apps, more = build_applications(records)
    stuck = find_stuck(apps, CTX)
    report = build_reports(apps, issues + more, stuck, CTX, "t.csv")[0]
    return report, render_report(report, page_size=page_size)


#: Clicks through the page and records, after each step, which rows are visible
#: (by their data-i, i.e. their position in last-name order) and the pager state.
PROBE = """
<script>
(function () {
  var log = [];
  var table = document.querySelectorAll("table.sortable")[0];
  var pager = table.nextElementSibling;
  function head(n) { return table.tHead.rows[0].cells[n].querySelector("button"); }
  function go(name) { pager.querySelector('[data-go="' + name + '"]').click(); }
  function snap(step) {
    var vis = Array.prototype.filter.call(table.tBodies[0].rows, function (r) { return !r.hidden; });
    log.push({
      step: step,
      visible: vis.map(function (r) { return +r.dataset.i; }),
      pos: pager.querySelector(".pos").textContent,
      disabled: ["first", "prev", "next", "last"].filter(function (n) {
        return pager.querySelector('[data-go="' + n + '"]').disabled; })
    });
  }
  snap("initial");
  go("next"); snap("next");
  go("last"); snap("last");
  head(3).click(); snap("days asc");
  head(3).click(); snap("days desc");
  go("prev"); snap("prev");
  head(0).click(); snap("name asc");
  head(0).click(); snap("name desc");
  go("first"); snap("first");
  go("prev"); snap("prev at first");
  var t2 = document.querySelectorAll("table.sortable")[1];
  log.push({step: "second table pager", hasPager: !!(t2.nextElementSibling &&
    t2.nextElementSibling.classList.contains("pager")),
    hidden: Array.prototype.filter.call(t2.tBodies[0].rows, function (r) { return r.hidden; }).length});
  var pre = document.createElement("pre"); pre.id = "probe";
  pre.textContent = JSON.stringify(log); document.body.appendChild(pre);
})();
</script>
"""


def run_in_chrome(html: str) -> list[dict]:
    with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False) as fh:
        fh.write(html.replace("</body>", PROBE + "</body>"))
    dom = subprocess.run(
        [CHROME, "--headless=new", "--disable-gpu", "--no-sandbox", "--dump-dom",
         Path(fh.name).as_uri()],
        capture_output=True, text=True, timeout=90,
    ).stdout
    m = re.search(r'<pre id="probe">(.*?)</pre>', dom, re.S)
    if not m:
        raise AssertionError("probe produced no output")
    return json.loads(unescape(m.group(1)))


@unittest.skipUnless(CHROME, "Chrome/Chromium not installed")
class PagingInBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report, html = build_page(own=60, unassigned=3)
        cls.steps = {s["step"]: s for s in run_in_chrome(html)}
        # Expected orders, computed here independently of the page's script.
        own = cls.report.own_results
        idx = list(range(len(own)))
        days = [r.days for r in own]
        cls.name_asc = idx
        cls.name_desc = idx[::-1]
        cls.days_asc = sorted(idx, key=lambda i: (days[i] is None, days[i] or 0, i))
        cls.days_desc = sorted(idx, key=lambda i: (days[i] is None, -(days[i] or 0), i))

    def assertPage(self, step, order, page, total_pages=3):
        s = self.steps[step]
        self.assertEqual(s["visible"], order[(page - 1) * 25: page * 25], step)
        first, last = (page - 1) * 25 + 1, min(page * 25, 60)
        self.assertEqual(s["pos"], f"Page {page} of {total_pages} · rows {first}–{last} of 60", step)

    def test_fixture_has_ties_and_unknown_days(self):
        days = [r.days for r in self.report.own_results]
        self.assertEqual(len(days), 60)
        self.assertIn(None, days)
        self.assertLess(len(set(days)), 30)  # plenty of ties

    def test_paging_in_default_order(self):
        self.assertPage("initial", self.name_asc, 1)
        self.assertPage("next", self.name_asc, 2)
        self.assertPage("last", self.name_asc, 3)
        self.assertEqual(len(self.steps["last"]["visible"]), 10)

    def test_resorting_keeps_page_number(self):
        self.assertPage("days asc", self.days_asc, 3)
        self.assertPage("days desc", self.days_desc, 3)
        self.assertPage("prev", self.days_desc, 2)
        self.assertPage("name asc", self.name_asc, 2)
        self.assertPage("name desc", self.name_desc, 2)
        self.assertPage("first", self.name_desc, 1)

    def test_unknown_days_last_in_both_directions(self):
        unknown = {i for i, r in enumerate(self.report.own_results) if r.days is None}
        for order in (self.days_asc, self.days_desc):
            self.assertEqual(set(order[-len(unknown):]), unknown)

    def test_buttons_disabled_at_ends(self):
        self.assertEqual(self.steps["initial"]["disabled"], ["first", "prev"])
        self.assertEqual(self.steps["next"]["disabled"], [])
        self.assertEqual(self.steps["last"]["disabled"], ["next", "last"])
        self.assertPage("prev at first", self.name_desc, 1)  # no-op, stays on page 1

    def test_short_table_has_no_pager(self):
        s = self.steps["second table pager"]
        self.assertFalse(s["hasPager"])
        self.assertEqual(s["hidden"], 0)


class PagingMarkupTests(unittest.TestCase):
    """No browser needed: what the HTML looks like before any script runs."""

    def test_all_rows_present_without_javascript(self):
        report, html = build_page(own=60, unassigned=3)
        self.assertEqual(html.count("<tr data-i="), 63)
        self.assertNotIn(" hidden", html.split("<tbody>")[1])  # nothing hidden server-side

    def test_page_size_attribute_and_print_rule(self):
        _, html = build_page(own=30, unassigned=0, page_size=10)
        self.assertIn('data-page-size="10"', html)
        self.assertIn("tbody tr[hidden] { display:table-row !important; }", html)
        self.assertIn("shown 10 per page", html)

    def test_paging_can_be_turned_off(self):
        _, html = build_page(own=30, unassigned=0, page_size=0)
        self.assertIn('data-page-size="0"', html)
        self.assertNotIn("per page", html)


if __name__ == "__main__":
    unittest.main()
