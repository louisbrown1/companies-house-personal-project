"""Finalise reporting-period metadata and filing evidence."""

from .document_context import identity_lines, parent_accounts_header
from .reporting_dates import explicit_period_duration, statement_period_durations


def finalise_filing(filing, document, gaps, document_memory):
    """Finalise verified evidence and release the filing's temporary memory."""
    try:
        if document is None or not filing.get("document_identity", {}).get("verified"):
            return

        period = filing["period"]
        pages = document["pages"]
        statement_pages = document.get("statement_pages", [])
        filing["column_durations"] = statement_period_durations(
            [page for page in pages if page["page"] in statement_pages]
        )
        for cover in pages:
            if cover["page"] > 3:
                continue
            for line in identity_lines(cover):
                duration = explicit_period_duration(line, period)
                if duration:
                    filing.update(duration, period_basis_page=cover["page"])

        parent_pages = {page["page"] for page in pages if parent_accounts_header(page)}
        for key in ("group_figures", "group_comparatives"):
            figures = filing.get(key, {})
            for metric in list(figures):
                if figures[metric].get("page") in parent_pages:
                    del figures[metric]
                    gaps.append(
                        f"{period}: group {metric} withheld because the cited page is parent-company accounts."
                    )
    finally:
        if document_memory is not None:
            document_memory.entries.clear()
