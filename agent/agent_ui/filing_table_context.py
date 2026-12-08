"""Prepare source context and temporary memory for filing statement tables."""

import asyncio
import logging
import os

from .document_memory import DocumentMemory

logger = logging.getLogger(__name__)


def create_filing_memory(document, company_name, period):
    if os.getenv("DOCUMENT_MEMORY_ENABLED", "0") != "1":
        return None
    return DocumentMemory(pdf_sha256=document["sha256"], company_name=company_name, period=period)


async def prepare_filing_table_context(path, document):
    from .table_interpretation import prepare_context

    try:
        return await asyncio.to_thread(prepare_context, path, document)
    except Exception as exc:
        logger.warning("Table scope context unavailable (%s)", type(exc).__name__)
        return document
