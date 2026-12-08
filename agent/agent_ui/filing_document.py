"""Load a filing PDF and record its initial verified source context."""

import asyncio

from . import filing_reader
from .filing_identity import verify_filing_identity


async def load_filing_document(
    filing, item, company_number, company_name, company_type, *, include_notes
):
    """Read the statement pages, verify identity and record discovery details."""
    period = filing["period"]
    path = await filing_reader.download_document(item["links"]["document_metadata"])
    peer_scan = not include_notes and company_type in {"retail", "trading"}
    document = (
        await asyncio.to_thread(filing_reader.read_statement_pages, path, peer_scan=True)
        if peer_scan
        else await asyncio.to_thread(filing_reader.read_statement_pages, path)
    )
    filing["sha256"] = document["sha256"]
    filing["banking"] = company_type == "bank"

    document = await verify_filing_identity(path, document, company_name, company_number, period)
    filing["document_identity"] = document["identity"]
    filing["document_discovery"] = {
        "statement_pages": document.get("statement_pages", []),
        "verified_sections": document.get("sections", []),
        "fallback_truncated": document.get("discovery", {}).get("fallback_truncated", False),
    }
    return path, document, peer_scan
