"""Process an individual accounts filing through evidence extraction."""

from . import filing_notes
from .business_profiles import apply_filing_profile, filing_issuer_website_candidates
from .filing_document import load_filing_document
from .filing_post_extraction import handle_filing_statement_outcome
from .filing_statements import extract_filing_statements
from .filing_table_context import create_filing_memory, prepare_filing_table_context
from .metric_coverage import enrich_statement_figures


async def process_filing(
    filing,
    item,
    company_number,
    company_name,
    state,
    result,
    *,
    prior_period,
    latest_filing,
    include_notes,
    coverage_targets,
):
    """Process the evidence in one selected filing."""
    period = filing["period"]
    report_gaps = result["gaps"]
    path, state.document, peer_scan = await load_filing_document(
        filing,
        item,
        company_number,
        company_name,
        state.company_type,
        include_notes=include_notes,
    )
    if not state.document["identity"]["verified"]:
        report_gaps.append(
            f"{period}: document cover identity/period could not be verified; extraction withheld."
        )
        return
    state.document, state.company_type = await apply_filing_profile(
        path, state.document, filing, state.company_type
    )
    if not state.document["identity"]["verified"]:
        report_gaps.append(
            f"{period}: activity-page OCR contradicted filing identity/period; extraction withheld."
        )
        return
    if latest_filing:
        result["company_type"] = state.company_type or "trading"

    filing["issuer_website_candidates"] = filing_issuer_website_candidates(
        state.document, company_name
    )

    if include_notes and state.company_type != "bank":
        await filing_notes.collect_business_disclosures(path, state.document, filing, report_gaps)

    state.document_memory = create_filing_memory(state.document, company_name, period)
    state.document = await prepare_filing_table_context(path, state.document)
    scoped, gaps = extract_filing_statements(
        filing, state.document, company_name, state.company_type, prior_period, report_gaps
    )
    statement_company_type = (
        "bank" if scoped and filing["banking"] else state.company_type or "trading"
    )
    coverage_verified = await enrich_statement_figures(
        path,
        filing,
        state.document,
        company_number,
        company_name,
        statement_company_type,
        prior_period,
        state.document_memory,
        peer_scan=peer_scan,
        targets=coverage_targets,
    )
    await handle_filing_statement_outcome(
        path,
        state.document,
        filing,
        company_name,
        state.company_type,
        prior_period,
        gaps,
        report_gaps,
        coverage_verified=coverage_verified,
        scoped=scoped,
        include_notes=include_notes,
        latest_filing=latest_filing,
    )
