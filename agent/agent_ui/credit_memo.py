"""Orchestrate drafting a credit memo from analyst-reviewed evidence."""

from contextvars import ContextVar

from .credit_memo_assessment import prepare_assessment
from .credit_memo_evidence import reviewed_facts
from .credit_memo_highlights import prioritise_facts
from .credit_memo_rendering import render_memo

report_facts: ContextVar[list | None] = ContextVar("report_facts", default=None)


async def draft_memo(company, facility, rows, reviews, analyst_view):
    facts = reviewed_facts(rows, reviews)
    assessment = await prepare_assessment(company, facility, facts, rows, reviews)
    focus = await prioritise_facts(facts, facility)
    return {
        "text": render_memo(company, facility, assessment, rows, reviews, facts, analyst_view),
        "highlight_ids": focus,
        "assessment": assessment.model_dump(mode="json"),
    }
