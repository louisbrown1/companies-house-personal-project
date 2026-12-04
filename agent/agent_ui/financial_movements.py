"""Tie historical movements to reviewed explanations without inventing causation."""

import logging
import sqlite3

from .evidence_graph import EvidenceGraph

TOPICS = {
    "net_interest_income": ("management_explanation",),
    "total_income": ("management_explanation",),
    "profit_before_tax": ("profit_before_tax_drivers", "management_explanation"),
    "loan_impairment_expense": ("loan_impairments",),
    "revenue": ("management_explanation",),
    "operating_profit": ("note_adjusted_operating_profit", "management_explanation"),
    "operating_margin": ("management_explanation", "note_adjusted_operating_profit"),
    "profit_after_tax": ("profit_after_tax_drivers", "management_explanation"),
    "operating_cash_flow": ("group_funding_terms", "cash_comparability"),
    "cash": ("cash_comparability", "group_funding_terms"),
    "current_ratio": ("cash_comparability", "group_funding_terms"),
    "customer_loans": ("loan_impairments",),
    "customer_deposits": ("funding",),
    "lease_liabilities": ("lease_maturity_schedule", "lease_terms"),
}


KEYWORDS = {
    "revenue": ("revenue", "sales", "like-for-like", "store openings", "turnover"),
    "operating_profit": ("operating profit", "adjusted", "cost pressures", "wages", "margin"),
    "operating_margin": ("margin", "gross-margin", "price investment", "adjusted"),
    "profit_before_tax": ("profit", "impairment", "cost", "interest"),
    "profit_after_tax": ("profit", "tax", "impairment"),
    "net_interest_income": ("interest", "margin", "deposit", "funding cost"),
    "total_income": ("income", "interest", "fee", "commission"),
    "cash": ("cash equivalents", "deposit", "matured", "restricted"),
    "operating_cash_flow": ("cash flow", "operating activities", "working capital", "transfer"),
    "customer_loans": ("lending", "loans", "impairment", "credit quality"),
    "customer_deposits": ("deposits", "funding", "liquidity"),
}
CONTEXT_TOPICS = {
    "net_interest_income": ("funding",),
    "total_income": ("funding",),
    "profit_before_tax": ("profit_cost_details", "loan_impairments", "management_explanation"),
    "customer_loans": ("securitisation",),
    "customer_deposits": ("liquidity_management", "securitisation"),
    "operating_cash_flow": ("related_party_transactions", "lease_terms"),
    "cash": ("liquidity_management", "related_party_transactions"),
}


def explain_movements(history, rows, reviews, *, use_graph=True, graph_path=None):
    if not use_graph:
        return _explain_movements(history, rows, reviews)
    try:
        with EvidenceGraph(graph_path) as graph:
            snapshot = graph.ingest(rows, reviews)
            return _explain_movements(history, rows, reviews, graph, snapshot)
    except (sqlite3.Error, OSError):
        logging.getLogger(__name__).warning(
            "Evidence graph unavailable; disclosure retrieval withheld"
        )
        return _explain_movements(history, rows, reviews, retrieval_failed=True)


def _explain_movements(history, rows, reviews, graph=None, snapshot=None, retrieval_failed=False):
    result = history.model_copy(deep=True)
    for series in result.series:
        for movement in series.movements:
            movement.explanations = []
            movement.explanation_ids = []
            movement.related_disclosures = []
            movement.graph_snapshot = None
            movement.evidence_retrieval_status = (
                "unavailable" if retrieval_failed else "complete" if graph else "not_run"
            )
            if movement.status == "withheld":
                movement.implication = (
                    "Resolve the source or comparability gap before interpreting this change."
                )
                continue
            topics = TOPICS.get(series.metric, ())
            candidates = [
                r
                for r in rows
                if r.get("kind") in {"note", "management"}
                and r.get("metric") in topics
                and r.get("scope") == series.scope
                and r.get("period") == str(movement.latest)
                and (review := reviews.get(r["id"]))
                and review.status == "confirmed"
                and review.reason
            ]
            candidates.sort(key=lambda r: topics.index(r["metric"]))
            selected = []
            seen = set()
            for row in candidates:
                if row["metric"] in seen:
                    continue
                seen.add(row["metric"])
                selected.append(row)
                if len(selected) == 2:
                    break
            if graph is not None:
                related = graph.related(
                    snapshot,
                    movement.evidence_ids,
                    series.scope,
                    movement.latest,
                    movement.source_filing_url,
                    tuple(dict.fromkeys((*topics, *CONTEXT_TOPICS.get(series.metric, ())))),
                    KEYWORDS.get(series.metric, ()),
                )
                indexed = {r["id"]: r for r in rows}
                eligible = [
                    r
                    for r in related
                    if r.metric in topics and r.review_status == "confirmed" and r.interpretation
                ]
                eligible.sort(key=lambda r: topics.index(r.metric))
                chosen = []
                for candidate in eligible:
                    if candidate.metric not in {r.metric for r in chosen}:
                        chosen.append(candidate)
                chosen = (chosen + [r for r in eligible if r not in chosen])[:2]
                selected = [indexed[r.evidence_id] for r in chosen]
                selected_ids = {r["id"] for r in selected}
                movement.related_disclosures = [
                    r for r in related if r.evidence_id not in selected_ids
                ][:2]
                movement.graph_snapshot = snapshot
            if retrieval_failed:
                selected = []
            for row in selected:
                attribution = (
                    "Management explanation (reviewed, not independently corroborated): "
                    if row["kind"] == "management"
                    else "Reviewed accounts interpretation: "
                )
                movement.explanations.append(attribution + reviews[row["id"]].reason)
                movement.explanation_ids.append(row["id"])
            if not selected:
                movement.explanations = [
                    "No reviewed, same-scope disclosure has been linked to explain this movement; its cause remains unestablished."
                ]
            if retrieval_failed:
                movement.explanations.append(
                    "Evidence graph unavailable; related-disclosure retrieval was withheld."
                )
            delta = movement.absolute_change
            if series.metric in {
                "operating_profit",
                "profit_before_tax",
                "profit_after_tax",
                "operating_margin",
            }:
                movement.implication = (
                    "The decline warrants testing earnings resilience and recovery assumptions."
                    if delta < 0
                    else "The improvement supports the historical earnings picture; verify whether it converts to sustainable cash."
                )
            elif series.metric in {"net_interest_income", "total_income"}:
                movement.implication = "Income changes affect earnings capacity; assess funding costs, margins, operating costs and credit losses before concluding that profitability improved."
            elif series.metric == "loan_impairment_expense":
                movement.implication = "Interpret the signed impairment charge or release alongside loan growth, staging and allowance coverage; this amount alone does not establish asset-quality improvement."
            elif series.metric in {"cash", "operating_cash_flow", "current_ratio"}:
                movement.implication = "Reconcile cash availability, working capital, investment and financing flows before judging repayment headroom."
            elif series.metric in {
                "customer_loans",
                "customer_deposits",
                "loan_deposit_ratio",
                "equity_assets_ratio",
            }:
                movement.implication = "Assess funding stability, asset quality and regulatory capital separately; this movement does not establish regulatory compliance."
            else:
                movement.implication = "Assess the change alongside margins, cash conversion and existing obligations; it does not establish forecast affordability."
    return result
