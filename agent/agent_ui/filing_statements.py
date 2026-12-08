"""Extract sourced statement figures for a selected filing."""

from . import figure_extraction


def extract_figures(document, period, company_name, column=0, conflict_keys=None):
    """Collect standalone figures and append conflicts to the filing's audit list."""
    figures, gaps, conflicts = figure_extraction.extract_figures(
        document, period, company_name, column
    )
    if conflict_keys is not None:
        for conflict in conflicts:
            conflict_keys.append(conflict)
    return figures, gaps


def extract_filing_statements(
    filing, document, company_name, company_type, prior_period, report_gaps
):
    """Populate current and comparative figures, preserving scoped and standalone gaps."""
    from .scoped_accounts import extract_scoped_figures, is_banking_document

    period = filing["period"]
    conflict_keys = filing["extraction_conflicts"] = []
    scoped = (
        company_type == "bank" or is_banking_document(document) or "group" in filing["description"]
    )
    if scoped:
        filing["banking"] = company_type == "bank" or is_banking_document(document)
        filing["figures"], gaps = extract_scoped_figures(
            document, period, company_name, "company", conflict_keys
        )
        filing["group_figures"], group_gaps = extract_scoped_figures(
            document, period, company_name, "group", conflict_keys
        )
        report_gaps.extend(f"{period}: {gap}" for gap in gaps + group_gaps)
        if prior_period:
            filing["comparatives"], _ = extract_scoped_figures(
                document, prior_period, company_name, "company", conflict_keys
            )
            filing["group_comparatives"], _ = extract_scoped_figures(
                document, prior_period, company_name, "group", conflict_keys
            )
    else:
        filing["figures"], gaps = extract_figures(document, period, company_name, 0, conflict_keys)
        if prior_period:
            filing["comparatives"], _ = extract_figures(
                document, prior_period, company_name, 1, conflict_keys
            )
    return scoped, gaps
