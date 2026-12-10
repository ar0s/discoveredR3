"""Stuck-candidate rules.

Each rule is a plain function that looks at one ``Application`` and returns a
``Match`` if the application is stuck for that reason (or ``None`` if not). The
``@stuck_rule`` decorator registers it along with how it is shown in the
report: label, colors, priority and an optional next action.

To add a rule::

    @stuck_rule(
        id="my-new-rule",
        code="d",
        label="Short label for the badge",
        description="One sentence for the legend.",
        color="#E0F2E9", text_color="#1D5C3A",
        priority=30,
    )
    def my_new_rule(app, ctx):
        if <condition>:
            return Match()
        return None

The rule shows up in the legend, the badges, the summary counts and the HTML
automatically. Thresholds live in ``EvaluationContext``, so they can be changed
from the command line without editing rules.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Callable

from .dedupe import Application
from .normalize import (
    ASSESSMENT_COMPLETED,
    INTERVIEW_REQUESTED,
    INTERVIEW_SCHEDULED,
    NEW_CANDIDATE,
    OFFER_SENT,
    SEND_ASSESSMENT,
    TERMINAL_STATUSES,
)

# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class EvaluationContext:
    """Everything a rule may depend on besides the application itself."""

    as_of: date
    stale_days: int = 7  # rule (c): stuck if unchanged for MORE than this many days
    grace_days: int = 1  # rules (a), (b): stuck if waiting MORE than this many days


#: Suggested next step for each status. A rule can override it.
NEXT_ACTIONS: dict[str, str] = {
    NEW_CANDIDATE: "Send the assessment to the candidate.",
    SEND_ASSESSMENT: "Confirm the assessment was sent, then remind the candidate to complete it.",
    ASSESSMENT_COMPLETED: "Review the assessment, then request an interview or reject.",
    INTERVIEW_REQUESTED: "Contact the candidate to schedule the interview, or reject if they don't respond.",
    INTERVIEW_SCHEDULED: "Record the interview outcome: send an offer or reject. Reschedule if the interview didn't happen.",
    OFFER_SENT: "Follow up on the offer. If it was accepted or declined, ask the office manager to close out the application.",
}


# --------------------------------------------------------------------------
# Rule machinery
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Match:
    """Returned by a rule that fires. ``note`` qualifies the match for the reader."""

    note: str | None = None


@dataclass(frozen=True)
class StuckRule:
    id: str
    code: str  # short letter shown in the legend, e.g. "a"
    label: str
    description: str
    color: str  # background color for the badge and the "Why stuck" cell
    text_color: str
    priority: int  # lower = more specific; the most specific match sets the row color
    check: Callable[[Application, EvaluationContext], Match | None]
    action: Callable[[Application], str] | None = None  # overrides NEXT_ACTIONS

    def evaluate(self, app: Application, ctx: EvaluationContext) -> Match | None:
        return self.check(app, ctx)


#: All registered rules, in registration order.
RULES: list[StuckRule] = []


def stuck_rule(*, id, code, label, description, color, text_color, priority, action=None):
    """Decorator that registers a rule function in ``RULES``."""

    def decorator(fn: Callable[[Application, EvaluationContext], Match | None]):
        if any(r.id == id for r in RULES):
            raise ValueError(f"duplicate rule id {id!r}")
        RULES.append(StuckRule(id, code, label, description, color, text_color,
                               priority, fn, action))
        return fn

    return decorator


def days_in_status(app: Application, ctx: EvaluationContext) -> int | None:
    """Whole days since the current status was set, or ``None`` if the date is missing."""
    if app.status_date is None:
        return None
    return max(0, (ctx.as_of - app.status_date).days)


UNKNOWN_DATE_NOTE = "Not verified: no status date, so the time limit could not be checked."


def _waiting_longer_than(app: Application, ctx: EvaluationContext, limit: int) -> Match | None:
    """Match if the application has waited more than ``limit`` days.

    A missing date still counts as a match, with a note, so no candidate is
    hidden just because the data is incomplete.
    """
    days = days_in_status(app, ctx)
    if days is None:
        return Match(UNKNOWN_DATE_NOTE)
    return Match() if days > limit else None


# --------------------------------------------------------------------------
# The rules
# --------------------------------------------------------------------------


@stuck_rule(
    id="assessment-no-followup",
    code="a",
    label="Assessment done, no follow-up",
    description="The candidate finished the assessment, but nobody has followed up "
                "(no interview requested and no rejection) for more than the grace period.",
    color="#E9DFFB", text_color="#4B2A86",
    priority=10,
)
def assessment_no_followup(app: Application, ctx: EvaluationContext) -> Match | None:
    if app.status != ASSESSMENT_COMPLETED:
        return None
    return _waiting_longer_than(app, ctx, ctx.grace_days)


@stuck_rule(
    id="interview-not-started",
    code="b",
    label="Interview requested, not scheduled",
    description="The candidate was invited to interview, but the interview hasn't been "
                "scheduled for more than the grace period.",
    color="#D7E9FB", text_color="#0D4A87",
    priority=20,
)
def interview_not_started(app: Application, ctx: EvaluationContext) -> Match | None:
    if app.status != INTERVIEW_REQUESTED:
        return None
    return _waiting_longer_than(app, ctx, ctx.grace_days)


@stuck_rule(
    id="status-stale",
    code="c",
    label="No change in over a week",
    description="The application status hasn't changed in more than a week. "
                "Rejected applications are never stuck.",
    color="#FDE7C8", text_color="#7F4500",
    priority=90,  # the most general rule; the specific ones take the row color
)
def status_stale(app: Application, ctx: EvaluationContext) -> Match | None:
    if app.status in TERMINAL_STATUSES:
        return None
    match = _waiting_longer_than(app, ctx, ctx.stale_days)
    if match and app.status == OFFER_SENT:
        offer_note = ("Treated as stuck because there is no \"Offer Accepted\" status. "
                      "If this candidate is done, tell the office manager.")
        match = Match(f"{match.note} {offer_note}" if match.note else offer_note)
    return match


# --------------------------------------------------------------------------
# Evaluation
# --------------------------------------------------------------------------


@dataclass
class StuckResult:
    app: Application
    matches: list[tuple[StuckRule, Match]] = field(default_factory=list)
    days: int | None = None

    @property
    def primary(self) -> StuckRule:
        return self.matches[0][0]

    @property
    def next_action(self) -> str:
        rule = self.primary
        if rule.action is not None:
            return rule.action(self.app)
        return NEXT_ACTIONS.get(self.app.status, "Review the application and update its status.")


def evaluate(app: Application, ctx: EvaluationContext,
             rules: list[StuckRule] | None = None) -> StuckResult | None:
    """Run every rule against ``app``. Returns ``None`` if it is not stuck."""
    rules = RULES if rules is None else rules
    matches = [(r, m) for r in rules if (m := r.evaluate(app, ctx)) is not None]
    if not matches:
        return None
    matches.sort(key=lambda rm: rm[0].priority)
    return StuckResult(app=app, matches=matches, days=days_in_status(app, ctx))


def find_stuck(apps: list[Application], ctx: EvaluationContext,
               rules: list[StuckRule] | None = None) -> list[StuckResult]:
    results = [res for app in apps if (res := evaluate(app, ctx, rules)) is not None]
    # Unknown days first (they could be arbitrarily old), then longest stuck first.
    results.sort(key=lambda r: (r.days is not None, -(r.days or 0), r.app.name))
    return results


def rules_by_priority(rules: list[StuckRule] | None = None) -> list[StuckRule]:
    return sorted(RULES if rules is None else rules, key=lambda r: r.priority)
