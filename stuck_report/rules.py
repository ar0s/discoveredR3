"""Stuck-candidate rules.

Each rule is a plain function that looks at one ``Application`` and returns a
``Match`` if the application is stuck for that reason, or ``None`` if not. The
``@stuck_rule`` decorator registers it with how it is shown on the page: label,
key text, colors, priority and an optional next step.

To add a rule::

    @stuck_rule(
        id="offer-no-response",
        code="e",                        # next free letter
        label="Offer unanswered",        # shown in the "Why stuck" cell
        description="Offer unanswered after 6+ days.",  # color key; {grace}/{stale} allowed
        color="#E8EAF6", text_color="#283593",
        priority=30,                     # lower wins when a row matches several rules
        action=lambda app: "Call the candidate about the offer.",  # optional
    )
    def offer_no_response(app, ctx):
        if app.status != OFFER_SENT:
            return None
        return _waiting_longer_than(app, ctx, 5)   # or Match() / Match("note")

A new rule appears in the color key and the "Why stuck" cells automatically.
``Match("note")`` shows the note under the status when that rule is the row's
reason. Without ``action``, the next step comes from ``NEXT_ACTIONS``.
Thresholds live in ``EvaluationContext``, so they can be changed from the
command line without editing rules.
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
    PRE_ASSESSMENT_STATUSES,
    TERMINAL_STATUSES,
    sort_name,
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
    NEW_CANDIDATE: "Send the assessment.",
    SEND_ASSESSMENT: "Remind the candidate to complete the assessment.",
    ASSESSMENT_COMPLETED: "Review the assessment, then request an interview or reject.",
    INTERVIEW_REQUESTED: "Contact the candidate to schedule the interview.",
    INTERVIEW_SCHEDULED: "Record the outcome: send an offer or reject.",
    OFFER_SENT: "Follow up on the offer. If it was accepted or declined, tell the office manager.",
}


# --------------------------------------------------------------------------
# Rule machinery
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Match:
    """Returned by a rule that fires. A ``note`` on the row's main reason is shown
    next to the status, e.g. "Score on file: 72"."""

    note: str | None = None


@dataclass(frozen=True)
class StuckRule:
    id: str
    code: str  # short letter shown in the legend, e.g. "a"
    label: str
    description: str  # may use {grace} and {stale}: the first day count that is stuck
    color: str  # background color for the badge and the "Why stuck" cell
    text_color: str
    priority: int  # lower = more specific; the most specific match sets the row color
    check: Callable[[Application, EvaluationContext], Match | None]
    action: Callable[[Application], str] | None = None  # overrides NEXT_ACTIONS

    def evaluate(self, app: Application, ctx: EvaluationContext) -> Match | None:
        return self.check(app, ctx)

    def describe(self, ctx: EvaluationContext) -> str:
        return self.description.format(grace=ctx.grace_days + 1, stale=ctx.stale_days + 1)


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


def _waiting_longer_than(app: Application, ctx: EvaluationContext, limit: int) -> Match | None:
    """Match if the application has waited more than ``limit`` days.

    A missing date still counts as a match, so no candidate is hidden just
    because the data is incomplete. (The page marks those days as unknown.)
    """
    days = days_in_status(app, ctx)
    if days is None:
        return Match()
    return Match() if days > limit else None


# --------------------------------------------------------------------------
# The rules
# --------------------------------------------------------------------------


@stuck_rule(
    id="assessment-no-followup",
    code="a",
    label="Assessment done, no follow-up",
    description="Finished the assessment, but no interview requested after {grace}+ days.",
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
    label="Interview not scheduled",
    description="Invited to interview, but nothing scheduled after {grace}+ days.",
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
    label="No update in over a week",
    description="Status unchanged for {stale}+ days.",
    color="#FDE7C8", text_color="#7F4500",
    priority=90,  # the most general rule; the specific ones take the row color
)
def status_stale(app: Application, ctx: EvaluationContext) -> Match | None:
    if app.status in TERMINAL_STATUSES:
        return None
    # Offer Sent is included: there is no "Offer Accepted" status, so the office
    # manager removes finished candidates by hand.
    return _waiting_longer_than(app, ctx, ctx.stale_days)


@stuck_rule(
    id="score-before-assessment",
    code="d",
    label="Status may be out of date",
    description="Has an assessment score, but the status says the assessment isn't done.",
    color="#D3F0EB", text_color="#0E5A4F",
    priority=5,  # a contradiction in the data is the first thing to resolve
    action=lambda app: ("Confirm whether the assessment was done, then fix the status "
                        "or have the score removed."),
)
def score_before_assessment(app: Application, ctx: EvaluationContext) -> Match | None:
    # No waiting period: either the status or the score is wrong, right now.
    if app.status in PRE_ASSESSMENT_STATUSES and app.score is not None:
        return Match(f"Score on file: {app.score}")
    return None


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
    # By last name, then first name; job title separates one person's applications.
    results.sort(key=lambda r: (*sort_name(r.app.name), r.app.job_title.casefold(), r.app.email))
    return results

