"""Enforce the per-filing budget and finalise evidence on every exit."""

import logging
from dataclasses import dataclass

from . import filing_workflow
from .document_memory import DocumentMemory
from .filing_budget import filing_budget
from .filing_finalisation import finalise_filing

logger = logging.getLogger(__name__)


@dataclass
class FilingState:
    company_type: str | None
    document: dict | None = None
    document_memory: DocumentMemory | None = None


async def run_filing(
    filing,
    item,
    company_number,
    company_name,
    company_type,
    result,
    *,
    seconds,
    prior_period,
    latest_filing,
    include_notes,
    coverage_targets,
):
    """Process and finalise a filing, returning the company type for later filings."""
    from .research_requests import report_progress

    period = filing["period"]
    report_gaps = result["gaps"]
    state = FilingState(company_type)
    try:
        async with filing_budget(f"{company_name} {period}", seconds):
            try:
                await filing_workflow.process_filing(
                    filing,
                    item,
                    company_number,
                    company_name,
                    state,
                    result,
                    prior_period=prior_period,
                    latest_filing=latest_filing,
                    include_notes=include_notes,
                    coverage_targets=coverage_targets,
                )
            except Exception as exc:
                logger.warning(
                    "Accounts extraction failed for period %s (%s)",
                    period,
                    type(exc).__name__,
                )
                report_gaps.append(
                    f"{period}: accounts download or extraction failed; financial figures unavailable."
                )
            finally:
                finalise_filing(filing, state.document, report_gaps, state.document_memory)
    except TimeoutError:
        filing["coverage_status"] = "partial_budget_exhausted"
        report_gaps.append(
            f"{period}: filing time budget exhausted; completed validated figures retained. Remaining statements/notes were not assessed; missing figures are not zero."
        )
        await report_progress(
            f"{company_name} {period}: filing budget exhausted; retaining completed evidence and page checkpoints."
        )
    return state.company_type
