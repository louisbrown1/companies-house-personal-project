"""Record research usage and hand report evidence to the review workflow."""

import json

from .research_requests import usage_summary


def append_research_usage(bundle):
    bundle.uncertainty.append("Research usage: " + json.dumps(usage_summary(), sort_keys=True))


def capture_review_facts(bundle, accounts, company_number):
    from .credit_memo import report_facts
    from .credit_memo_evidence import collect_review_facts

    captured = report_facts.get()
    if captured is None:
        return

    from .management_evidence import filing_website_rows

    document_hashes = {
        filing["url"]: filing["sha256"]
        for filing in accounts.get("filings", [])
        if filing.get("url") and filing.get("sha256")
    }
    captured[:] = collect_review_facts(bundle, company_number, document_hashes)
    captured.extend(filing_website_rows(accounts))
    for row in captured:
        digest = document_hashes.get(row.get("url", "").partition("#")[0])
        if digest:
            row["source_pdf_sha256"] = digest
