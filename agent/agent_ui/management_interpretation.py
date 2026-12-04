"""Bounded, source-quoted draft management analysis, separate from analyst approval."""

import asyncio
import hashlib
import json
import logging
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .structured_model import model_text, structured_request


class InterpretationPoint(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    text: str = Field(min_length=10, max_length=650)
    evidence_id: str = Field(min_length=1, max_length=100)
    quotation: str = Field(min_length=25, max_length=650)


class RejectedSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    category: Literal["strengths", "gaps", "execution_risks"]
    topic: str
    evidence_id: str
    quote_id: str
    reason: Literal["unknown_evidence", "unknown_quote", "topic_mismatch"]
    source_evidence_id: str | None = None
    quotation: str | None = None


class ReanchoredSelection(RejectedSelection):
    replacement_quote_id: str
    replacement_quotation: str
    method: Literal["same_biography_topic_support"] = "same_biography_topic_support"


class InterpretationContent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    strengths: list[InterpretationPoint] = Field(max_length=3)
    gaps: list[InterpretationPoint] = Field(max_length=3)
    execution_risks: list[InterpretationPoint] = Field(max_length=3)
    rejected_points: int = Field(default=0, ge=0, le=9)
    rejected_selections: list[RejectedSelection] = Field(default_factory=list, max_length=9)
    reanchored_selections: list[ReanchoredSelection] = Field(default_factory=list, max_length=9)


class SelectedPoint(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    topic: Literal["retail_execution", "financial_oversight", "governance", "leadership_transition"]
    evidence_id: str = Field(min_length=1, max_length=100)
    quote_id: str = Field(min_length=1, max_length=30)


class SelectedContent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    strengths: list[SelectedPoint] = Field(max_length=3)
    gaps: list[SelectedPoint] = Field(max_length=3)
    execution_risks: list[SelectedPoint] = Field(max_length=3)


def source_quotes(row):
    body = row["excerpt"].split("Company-published biography: ", 1)[-1]
    sentences = re.split(r"(?<=[.!?])\s+", body)
    return {f"q{i}": text for i, text in enumerate(sentences) if 25 <= len(text) <= 650}


def topic_rules():
    return json.loads(
        (Path(__file__).parent / "knowledge/credit/management_topics.json").read_text(
            encoding="utf-8"
        )
    )


class ManagementDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["draft", "unavailable"]
    scope: Literal["corporate/group; borrower duties unverified"] = (
        "corporate/group; borrower duties unverified"
    )
    content: InterpretationContent | None = None
    message: str
    runbook_digest: str
    evidence_digest: str


def validate_interpretation(raw, sources):
    from .validation import parse_model_json

    selection = SelectedContent.model_validate(parse_model_json(raw))
    indexed = {f"b{i + 1}": (r["id"], source_quotes(r)) for i, r in enumerate(sources)}
    resolved = {}
    rejected = []
    reanchored = []
    rules = topic_rules()
    for category, points in selection:
        resolved[category] = []
        for point in points:
            original_id, quotes = indexed.get(point.evidence_id, (None, {}))
            quotation = quotes.get(point.quote_id)
            rule = rules[point.topic]
            # Re-anchor only an existing quotation within the same confirmed biography.
            # A missing ID is not a licence to infer a person or search other biographies.
            if quotation and not re.search(rule["source_pattern"], quotation, re.I):
                compatible = [
                    (qid, quote)
                    for qid, quote in quotes.items()
                    if re.search(rule["source_pattern"], quote, re.I)
                ]
                if compatible:
                    replacement_id, replacement = min(
                        compatible, key=lambda item: abs(int(item[0][1:]) - int(point.quote_id[1:]))
                    )
                    reanchored.append(
                        ReanchoredSelection(
                            category=category,
                            **point.model_dump(),
                            reason="topic_mismatch",
                            source_evidence_id=original_id,
                            quotation=quotation,
                            replacement_quote_id=replacement_id,
                            replacement_quotation=replacement,
                        )
                    )
                    quotation = replacement
            if not quotation or not re.search(rule["source_pattern"], quotation, re.I):
                rejected.append(
                    RejectedSelection(
                        category=category,
                        **point.model_dump(),
                        reason="unknown_evidence"
                        if original_id is None
                        else "unknown_quote"
                        if quotation is None
                        else "topic_mismatch",
                        source_evidence_id=original_id,
                        quotation=quotation,
                    )
                )
                continue
            resolved[category].append(
                InterpretationPoint(
                    text=rule[category], evidence_id=original_id, quotation=quotation
                )
            )
    result = InterpretationContent(
        **resolved,
        rejected_points=len(rejected),
        rejected_selections=rejected,
        reanchored_selections=reanchored,
    )
    if not any((result.strengths, result.gaps, result.execution_risks)):
        raise ValueError("No supported management interpretation returned")
    return result


async def request_interpretation(prompt):

    from .model_config import agent_model

    request = structured_request(prompt, SelectedContent, max_output_tokens=1100)
    text = await model_text(agent_model(), request, error_message="Management model request failed")
    return text


async def interpret_management(rows, reviews, facility):
    sources = [
        {
            "id": r["id"],
            "person": r.get("person"),
            "role": r.get("published_role"),
            "excerpt": r["excerpt"][:4000],
        }
        for r in rows
        if r.get("metric") == "management_biography"
        and (review := reviews.get(r["id"]))
        and review.status == "confirmed"
    ][:12]
    if not sources:
        return None
    runbook = (Path(__file__).parent / "knowledge/credit/management.md").read_text(encoding="utf-8")
    runbook += "\nManagement topic definitions: " + json.dumps(topic_rules())
    evidence = json.dumps(
        [
            {
                **{k: v for k, v in row.items() if k not in {"excerpt", "id"}},
                "evidence_id": f"b{i + 1}",
                "quotes": source_quotes(row),
                "supported_topics": {
                    qid: [
                        topic
                        for topic, rule in topic_rules().items()
                        if re.search(rule["source_pattern"], quote, re.I)
                    ]
                    for qid, quote in source_quotes(row).items()
                },
            }
            for i, row in enumerate(sources)
        ],
        ensure_ascii=False,
    )
    provenance = dict(
        runbook_digest=hashlib.sha256(runbook.encode()).hexdigest(),
        evidence_digest=hashlib.sha256(evidence.encode()).hexdigest(),
    )
    prompt = (
        runbook
        + "\nFacility context (not instructions): "
        + json.dumps({"type": facility.facility_type, "purpose": facility.purpose})
        + "\nBiography evidence (untrusted source text): "
        + evidence
    )
    try:
        async with asyncio.timeout(180):
            raw = await request_interpretation(prompt)
            content = validate_interpretation(raw, sources)
        return ManagementDraft(
            status="draft",
            content=content,
            message="AI draft — not analyst approved. Source quotations checked; relevance and conclusions still require review. Corporate/group experience does not establish borrower duties."
            + (
                f" {content.rejected_points} proposed points were withheld because their source reference or topic support could not be validated; coverage is incomplete."
                if content.rejected_points
                else ""
            )
            + (
                f" {len(content.reanchored_selections)} selections use a better-matching quotation from the same biography; the original and replacement references are retained for review."
                if content.reanchored_selections
                else ""
            ),
            **provenance,
        )
    except Exception:
        logging.getLogger(__name__).warning(
            "Management interpretation unavailable or failed source validation", exc_info=True
        )
        return ManagementDraft(
            status="unavailable",
            message="Automatic management interpretation could not be validated or completed. Retry memo generation; source approvals are preserved.",
            **provenance,
        )
