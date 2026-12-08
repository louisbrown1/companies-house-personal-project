"""Retrieve source notes and attach validated disclosures to a filing."""

import asyncio
import logging

from . import filing_reader

logger = logging.getLogger(__name__)


async def collect_business_disclosures(path, document, filing, gaps):
    period = filing["period"]
    from .filing_peers import disclosure_passages

    try:
        filing["business_passages"] = await asyncio.to_thread(disclosure_passages, path, document)
    except Exception as exc:
        gaps.append(f"{period}: business disclosures unavailable ({type(exc).__name__}).")


async def collect_scoped_notes(
    path, document, filing, company_name, gaps, *, include_notes, latest_filing
):
    period = filing["period"]
    # Banking disclosures have their own scope/unit rules.
    if filing["banking"] and not include_notes:
        from .banking_notes import extract_banking_notes

        filing["banking_notes"] = extract_banking_notes(document, period, company_name)
        gaps.append(
            "Detailed notes not retrieved; regulatory coverage is limited to statement context."
        )
    elif filing["banking"] and latest_filing:
        try:
            from .banking_notes import extract_banking_notes
            from .page_selection import select_note_pages

            def missing_regulatory(candidate):
                found = {
                    m["metric"]
                    for m in extract_banking_notes(candidate, period, company_name)["metrics"]
                    if m["period"] == period and m["scope"] == "company"
                }
                return sorted({"cet1", "lcr", "nsfr"} - found)

            notes_doc, filing["page_selection"] = await select_note_pages(
                path, document, "bank", evidence_check=missing_regulatory
            )
            notes = extract_banking_notes(notes_doc, period, company_name)
            if notes["retry_pages"]:
                notes_doc = await asyncio.to_thread(
                    filing_reader.refine_note_pages,
                    path,
                    notes_doc,
                    notes["retry_pages"],
                )
                notes = extract_banking_notes(notes_doc, period, company_name)
            filing["banking_notes"] = notes
            gaps.append(
                f"{period}: Targeted note retrieval selected {len(filing['page_selection']['selected_pages'])} PDF pages; selection is not evidence that every requested field was validated. Unselected disclosures remain unreviewed."
            )
        except Exception as exc:
            logger.warning("Banking notes extraction failed (%s)", type(exc).__name__)
            gaps.append(
                "Banking notes extraction failed; capital and regulatory liquidity coverage remain incomplete."
            )
    elif not filing["banking"]:
        gaps.append(f"{period}: Group notes require further review.")


async def collect_standalone_notes(path, document, filing, company_name, company_type, prior, gaps):
    period = filing["period"]
    try:
        from .accounts_notes import (
            extract_notes,
            missing_funding_directions,
        )
        from .page_selection import select_note_pages

        def missing_trading(candidate):
            if not prior:
                return []
            if company_type in {"insurance_carrier", "insurance_broker"}:
                return {}
            found = extract_notes(candidate, period, prior, company_name, company_type)
            missing = {}
            if not found["maturities"]:
                missing["leases"] = (
                    "No validated maturity schedule: inspect liquidity risk or financial risk management for undiscounted lease liability maturities; accounting policies are insufficient."
                )
            directions = missing_funding_directions(found)
            if directions:
                missing["related_parties"] = (
                    f"No validated intercompany {', '.join(directions)} amounts: inspect related-party and debtor/creditor notes separately. One direction does not establish the other."
                )
            if not all(
                k in found["pairs"]
                for k in (
                    "wages_and_salaries",
                    "social_security_costs",
                    "pension_costs",
                    "share_based_payments",
                )
            ):
                missing["employee_costs"] = (
                    "Employee-cost amounts remain incomplete: inspect employee remuneration or staff-cost disclosures."
                )
            return missing

        notes_document, filing["page_selection"] = await select_note_pages(
            path,
            document,
            company_type or "trading",
            evidence_check=missing_trading,
        )
        if prior:
            filing["notes"] = extract_notes(
                notes_document, period, prior, company_name, company_type
            )
            if filing["notes"]["retry_pages"]:
                notes_document = await asyncio.to_thread(
                    filing_reader.refine_note_pages,
                    path,
                    notes_document,
                    filing["notes"]["retry_pages"],
                )
                filing["notes"] = extract_notes(
                    notes_document,
                    period,
                    prior,
                    company_name,
                    company_type,
                )
            gaps.extend(f"{period}: {gap}" for gap in filing["notes"]["gaps"])
        else:
            gaps.append("Comparative period unavailable; notes comparison not attempted.")
    except Exception as exc:
        logger.warning("Accounts notes extraction failed (%s)", type(exc).__name__)
        gaps.append(
            "Notes extraction failed; statement figures remain available. Lease commitments and group exposures are incomplete."
        )
