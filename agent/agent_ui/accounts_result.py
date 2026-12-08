"""Build the accounts result and record report-level coverage limits."""

import logging

logger = logging.getLogger(f"{__package__}.accounts")


def new_accounts_result():
    return {"filings": [], "gaps": []}


def record_history_failure(result, exc):
    logger.warning("Accounts filing selection failed (%s)", type(exc).__name__)
    result["gaps"].append("Accounts filing history unavailable; financial health not assessed.")


def finish_accounts_result(result):
    result["gaps"].append(
        "Accounts are historical filings. OCR figures and note excerpts need source review. Only selected notes are analysed; audit opinions, covenant compliance, complete guarantees, restatements and post-balance-sheet events have not been independently assessed. No credit score or lending decision is inferred."
    )
    return result
