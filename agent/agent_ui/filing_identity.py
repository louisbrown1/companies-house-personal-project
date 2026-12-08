"""Verify registry-bound filing identity and period against source pages."""

import asyncio

from . import document_context, filing_reader


async def verify_filing_identity(path, document, company_name, company_number, period):
    """Bind filing-history provenance and retry uncertain dates with targeted OCR."""
    document = {
        **document,
        "registry_binding": {
            "source": "companies_house_filing_history",
            "company_number": company_number,
            "period": period,
        },
    }
    document = document_context.bind_document(document, company_name, company_number, period)
    if document["identity"]["verified"]:
        return document

    # Reread the cover and contradictory statement headers using source OCR.
    retry_pages = sorted(
        {1, 2, 3}
        | {
            evidence["page"]
            for evidence in document["identity"]["evidence"]["statement_dates"]
            if evidence["latest_header_date"] != period
        }
    )[:6]
    refined = await asyncio.to_thread(filing_reader.refine_note_pages, path, document, retry_pages)
    return document_context.bind_document(refined, company_name, company_number, period)
