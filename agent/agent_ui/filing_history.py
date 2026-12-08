"""Retrieve accounts history, construct filing records and reuse verified comparatives."""

import re
from datetime import date

FILING_HISTORY_PAGE_SIZE = 100


async def fetch_filing_history(registry_tool, company_number):
    return await registry_tool(
        "filing_history",
        {
            "company_number": company_number,
            "category": "accounts",
            "items_per_page": FILING_HISTORY_PAGE_SIZE,
        },
    )


def latest_periods(items, limit=2):
    """Latest filing for each distinct made-up date, ordered by reporting date."""
    periods = {}
    for item in items:
        period = item.get("description_values", {}).get("made_up_date", "")
        try:
            date.fromisoformat(period)
        except (ValueError, TypeError):
            continue
        if item.get("category") != "accounts" or not item.get("links", {}).get("document_metadata"):
            continue
        if period not in periods or item.get("date", "") > periods[period].get("date", ""):
            periods[period] = item
    if limit not in {2, 3, 4, 5}:
        raise ValueError("Accounts history must cover two to five periods")
    return [periods[p] for p in sorted(periods, reverse=True)[:limit]]


def filing_history_warnings(history, selected_count):
    warnings = []
    if history.get("total_count", 0) > FILING_HISTORY_PAGE_SIZE:
        warnings.append(
            f"Selection is limited to the latest {FILING_HISTORY_PAGE_SIZE} accounts filing records."
        )
    if selected_count < 2:
        warnings.append("Fewer than two distinct accounts reporting periods are available.")
    return warnings


def build_filing_record(item, company_number):
    """Build the report's filing record from a selected registry entry."""
    period = item["description_values"]["made_up_date"]
    transaction = item.get("transaction_id", "")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", transaction):
        raise ValueError("Invalid filing identifier")
    return {
        "period": period,
        "filed": item.get("date"),
        "description": item.get("description"),
        "url": f"https://find-and-update.company-information.service.gov.uk/company/{company_number}/filing-history/{transaction}/document?format=pdf&download=0",
        "figures": {},
    }


def apply_comparative_reuse(filings, selected_count, company_type, report_gaps, *, enabled):
    """Reuse the preceding filing's verified comparatives for the oldest selected filing."""
    if not enabled or len(filings) < 2 or len(filings) != selected_count:
        return False

    previous, filing = filings[-2:]
    period = filing["period"]
    if not comparative_history_complete(previous, period, company_type):
        return False

    filing["covered_by_comparative"] = previous["url"]
    report_gaps.append(
        f"{period}: history uses the preceding filing's validated comparative columns; a separate older extraction was not needed."
    )
    return True


def comparative_history_complete(filing, period, company_type):
    """Avoid rescanning an older PDF only when its core history is already sourced."""
    required = (
        {"customer_loans", "customer_deposits", "total_assets", "total_equity"}
        if company_type == "bank"
        else {"profit_before_tax", "total_assets", "total_equity", "cash", "operating_cash_flow"}
        if company_type == "insurance_carrier"
        else {
            "revenue",
            "operating_profit",
            "operating_cash_flow",
            "cash",
            "current_assets",
            "current_liabilities",
        }
    )
    comparative = filing.get("comparatives", {})
    return filing.get("document_identity", {}).get("verified", False) and all(
        metric in comparative
        and comparative[metric].get("period") == period
        and comparative[metric].get("scope") == "company"
        and comparative[metric].get("excerpt")
        and comparative[metric].get("page")
        for metric in required
    )
