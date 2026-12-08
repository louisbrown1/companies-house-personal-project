"""Real filing regressions for insurance revenue and corroborated activity text."""

import gzip
import hashlib
import json
import os
from pathlib import Path

import pytest

from agent_ui import business_profiles, filing_reader
from agent_ui import table_interpretation as tables


def source():
    with gzip.open(
        Path(__file__).parent / "fixtures/axa_insurer_validation.json.gz", "rt", encoding="utf-8"
    ) as stream:
        return json.load(stream)


@pytest.mark.asyncio
async def test_cached_interest_revenue_mapping_is_rejected_without_losing_insurance_revenue(
    tmp_path, monkeypatch
):
    data = source()
    monkeypatch.setattr(filing_reader, "CACHE", tmp_path)
    table = next(
        t
        for t in tables.build_tables(data["refined"], ["2025-12-31", "2024-12-31"])
        if t["page"] == 27
    )
    identity = data["refined"]["identity"]
    signature = (
        tables.VERSION
        + os.getenv("GEMMA_MODEL", "")
        + json.dumps(table, sort_keys=True)
        + json.dumps(identity, sort_keys=True)
    )
    path = tmp_path / (hashlib.sha256(signature.encode()).hexdigest() + "-table-plan.json")
    path.write_text(json.dumps(data["cached_plan"]), encoding="utf-8")
    facts, audit = await tables.interpret_table(table, identity)
    revenue = facts["company", "2025-12-31", "revenue"]
    assert revenue["value"] == "2721" and revenue["scale"] == 1000000
    assert revenue["source_label"] == "Insurance revenue"
    assert audit["status"] == "cached" and not audit["conflicts"]
    assert audit["rejected"] == [{"row": "p27r9", "reason": "incompatible accounting meaning"}]


@pytest.mark.parametrize(
    "label", ["Finance income - interest revenue", "Investment revenue", "Dividend revenue"]
)
def test_component_income_cannot_be_total_revenue(label):
    assert not tables.metric_compatible("revenue", label)
    assert tables.metric_compatible("revenue", "Insurance revenue")


def test_actual_activity_requires_corroborated_image_text():
    data = source()
    assert business_profiles.classify_document(data["original"]).status == "unresolved"
    profile = business_profiles.classify_document(data["refined"])
    assert profile.profile == "insurance_carrier" and profile.status == "supported"
    assert profile.evidence[0].page == 4
    assert "writing general insurance business" in profile.evidence[0].quotation
    page = next(p for p in data["refined"]["pages"] if p["page"] == 4)
    cell = next(b for b in page["boxes"] if "principal and ongoing activity" in b["text"])
    cell["fallback"]["readings"] = ["Unrelated text"] * 2
    assert business_profiles.classify_document(data["refined"]).status == "unresolved"


@pytest.mark.asyncio
async def test_profile_retry_uses_observed_page_and_stops_after_recovery(monkeypatch):
    data = source()
    calls = []

    def refine(path, document, pages):
        calls.append(pages)
        return data["refined"]

    monkeypatch.setattr(filing_reader, "refine_note_pages", refine)
    filing = {"banking": True}
    document, company_type = await business_profiles.apply_filing_profile(
        Path("unused.pdf"), data["original"], filing, "insurance_carrier"
    )
    assert calls == [[4]] and filing["business_profile_retry"]["pages"] == [4]
    assert filing["business_profile"]["status"] == "supported"
    assert filing["business_profile"]["profile"] == company_type == "insurance_carrier"
    assert filing["document_identity"] == document["identity"] and document["identity"]["verified"]
    assert filing["banking"] is False
    calls.clear()
    await business_profiles.classify_with_ocr(Path("unused.pdf"), document, "insurance_carrier")
    assert not calls


@pytest.mark.asyncio
async def test_profile_retry_preserves_identity_conflicts(monkeypatch):
    data = source()
    for page in data["refined"]["pages"]:
        for box in page["boxes"]:
            box["text"] = box["text"].replace("00078950", "00078951")
    monkeypatch.setattr(filing_reader, "refine_note_pages", lambda *args: data["refined"])
    document, profile, audit = await business_profiles.classify_with_ocr(
        Path("unused.pdf"), data["original"], "insurance_carrier"
    )
    assert not document["identity"]["verified"]
    assert profile.status == "unresolved" and audit["status"] == "identity_conflict"
