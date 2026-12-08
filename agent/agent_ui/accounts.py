"""Select, collect and validate filings for an accounts report."""

from . import filing_history
from .accounts_result import finish_accounts_result, new_accounts_result, record_history_failure
from .selected_filings import process_selected_filings


async def collect_accounts(
    company_number,
    company_name,
    registry_tool,
    company_type=None,
    *,
    include_notes=True,
    period_limit=2,
    reuse_comparatives=True,
    deadline=None,
    coverage_targets=None,
):
    result = new_accounts_result()
    try:
        history = await filing_history.fetch_filing_history(registry_tool, company_number)
        selected = filing_history.latest_periods(history.get("items", []), period_limit)
        result["gaps"].extend(filing_history.filing_history_warnings(history, len(selected)))
        await process_selected_filings(
            selected,
            company_number,
            company_name,
            company_type,
            result,
            include_notes=include_notes,
            reuse_comparatives=reuse_comparatives,
            deadline=deadline,
            coverage_targets=coverage_targets,
        )
    except Exception as exc:
        record_history_failure(result, exc)
    return finish_accounts_result(result)
