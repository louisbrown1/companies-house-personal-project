"""Report remaining statement gaps and route filing note retrieval."""

from . import figure_extraction, filing_notes


async def handle_filing_statement_outcome(
    path,
    document,
    filing,
    company_name,
    company_type,
    prior_period,
    statement_gaps,
    report_gaps,
    *,
    coverage_verified,
    scoped,
    include_notes,
    latest_filing,
):
    """Report coverage outcomes before retrieving eligible notes."""
    period = filing["period"]
    if not coverage_verified:
        report_gaps.append(
            f"{period}: higher-resolution source identity/period conflicts; financial extraction withheld."
        )
        return
    if scoped:
        if not filing["figures"] and not filing["group_figures"]:
            report_gaps.append(
                f"{period}: No validated statement facts after section discovery and model-assisted mapping."
            )
        await filing_notes.collect_scoped_notes(
            path,
            document,
            filing,
            company_name,
            report_gaps,
            include_notes=include_notes,
            latest_filing=latest_filing,
        )
        return
    report_gaps.extend(
        f"{period}: {gap}"
        for gap in figure_extraction.unresolved_extraction_gaps(statement_gaps, filing["figures"])
    )
    if include_notes and latest_filing:
        await filing_notes.collect_standalone_notes(
            path,
            document,
            filing,
            company_name,
            company_type,
            prior_period or "",
            report_gaps,
        )
