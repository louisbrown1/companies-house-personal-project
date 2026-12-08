"""Process an ordered selection of accounts filings."""

from . import filing_lifecycle
from .filing_budget import allocate_filing_seconds, report_filing_start
from .filing_history import apply_comparative_reuse, build_filing_record


async def process_selected_filings(
    selected,
    company_number,
    company_name,
    company_type,
    result,
    *,
    include_notes,
    reuse_comparatives,
    deadline,
    coverage_targets,
):
    """Process selected filings in order, carrying the company type forward."""
    for filing_index, item in enumerate(selected):
        filing = build_filing_record(item, company_number)
        result["filings"].append(filing)
        if apply_comparative_reuse(
            result["filings"],
            len(selected),
            company_type,
            result["gaps"],
            enabled=reuse_comparatives,
        ):
            continue
        seconds = allocate_filing_seconds(deadline)
        if not await report_filing_start(
            filing, company_name, filing_index + 1, len(selected), seconds, result["gaps"]
        ):
            continue
        prior_period = (
            selected[filing_index + 1]["description_values"]["made_up_date"]
            if filing_index + 1 < len(selected)
            else None
        )
        company_type = await filing_lifecycle.run_filing(
            filing,
            item,
            company_number,
            company_name,
            company_type,
            result,
            seconds=seconds,
            prior_period=prior_period,
            latest_filing=filing_index == 0,
            include_notes=include_notes,
            coverage_targets=coverage_targets,
        )
