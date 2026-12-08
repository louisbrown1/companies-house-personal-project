"""Assemble financial evidence and select source-backed observations for the report."""

from . import report_highlights
from .financial_health import add_financial_evidence
from .okf_context import load_context, prompt_context
from .validation import EvidenceBundle


async def build_report_financial_evidence(bundle, groups, accounts, company_type, user_text):
    add_financial_evidence(bundle, groups, accounts)
    context = load_context("bank" if groups.get("banking") else company_type)
    if context["manifest"]["excluded"]:
        bundle.uncertainty.append(
            "Some accounting interpretation context was unavailable, stale or invalid; source validation still applies."
        )
    observations = set(groups["financial_observations"])
    if observations:
        financial_bundle = EvidenceBundle(
            evidence=[item for item in bundle.evidence if item.evidence_id in observations],
            uncertainty=[],
        )
        try:
            groups["financial_selected"] = await report_highlights.select_highlights(
                financial_bundle,
                (
                    "For banking accounts select latest company and group profitability, net interest income, customer loans/deposits and cash. Keep company and group scopes distinct; no regulatory capital or liquidity conclusion. "
                    if groups.get("banking")
                    else "Produce a balanced financial health section: prefer the latest operating margin, current ratio, cash flow and changes in revenue and profitability. Include deteriorating profitability when present. "
                )
                + prompt_context(context)
                + user_text,
            )
        except Exception:
            bundle.uncertainty.append(
                "Model financial observation selection failed. Extracted financial figures remain available, without a model assessment."
            )
