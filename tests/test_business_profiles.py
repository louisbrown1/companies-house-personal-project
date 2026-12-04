from datetime import date
from pathlib import Path

import pytest
from fixture_documents import business_profile_document as document
from pydantic import ValidationError

from agent_ui.account_fields import fields_for
from agent_ui.business_profiles import INSURANCE_PROFILES, BusinessProfile, classify_document
from agent_ui.okf_context import load_context
from agent_ui.peer_comparison import load_peer_runbook, sector_accounts_verified


@pytest.mark.parametrize(
    "text,expected",
    [
        ("The company is an insurer carrying on general insurance business.", "insurance_carrier"),
        (
            "The company continued its principal activity of underwriting reinsurance contracts.",
            "insurance_carrier",
        ),
        ("The company is an insurance broker earning commissions.", "insurance_broker"),
        (
            "The company continued its principal activity of insurance distribution.",
            "insurance_broker",
        ),
        (
            "The Company continued its principal activity as an employing entity and expense processing administrator on behalf of the International Insurance and Mutual Reinsurance segments.",
            "insurance_service",
        ),
    ],
)
def test_company_activity_selects_profile_with_source(text, expected):
    result = classify_document(document(text))
    assert result.profile == expected and result.status == "supported"
    assert result.evidence[0].quotation == text
    assert result.evidence[0].page == 4
    assert result.company_number == "12345678" and result.pdf_sha256 == "a" * 64


@pytest.mark.parametrize(
    "text",
    [
        "Example Insurance Limited. Insurance contracts and reinsurance accounting policies.",
        "The group is an insurer carrying on general insurance business.",
        "The company is not an insurer and does not underwrite insurance.",
        "The company was formerly an insurance broker.",
        "The company is a customer of an insurance broker.",
        "The company is a supplier of services to insurance brokers.",
        "The company is a subsidiary of an insurer.",
        "The company is a customer of an insurer.",
        "The company provides administrative services to insurance customers.",
    ],
)
def test_brand_group_policy_negation_and_counterparties_are_not_profiles(text):
    assert classify_document(document(text)).status == "unresolved"


def test_identity_confidence_conflict_and_model_invariants():
    text = "The company is an insurer writing insurance contracts."
    assert classify_document(document(text, verified=False)).profile is None
    assert classify_document(document(text, score=0.7)).profile is None
    result = classify_document(document(text + " The company is an insurance broker."))
    assert result.status == "conflicting" and result.profile is None
    with pytest.raises(ValidationError):
        BusinessProfile(profile="insurance_carrier", status="supported")


@pytest.mark.parametrize("profile", INSURANCE_PROFILES)
def test_profile_fields_context_and_peer_policy_are_distinct_and_bounded(profile):
    fields = fields_for(profile)
    ids = {f.field_id for f in fields}
    assert len(ids) == len(fields)
    assert not ids & {"cet1", "lcr", "nsfr"}
    assert ("insurance_capital" in ids) == (profile == "insurance_carrier")
    assert ("client_money" in ids) == (profile == "insurance_broker")
    assert ("service_cost_recovery" in ids) == (profile == "insurance_service")
    for folder in ["accounts", "navigation"]:
        context = load_context(
            profile, root=Path("agent/agent_ui/knowledge") / folder, today=date(2026, 11, 22)
        )
        assert [c["id"] for c in context["manifest"]["concepts"]] == ["common", profile]
        assert not context["manifest"]["excluded"] and len(context["text"]) <= 6000
    policy, _, _ = load_peer_runbook(profile)
    assert policy.sector == profile
    assert ("current_ratio" in policy.metrics) == (profile == "insurance_service")


def test_peer_admission_requires_same_supported_company_activity():
    from fixture_accounts import financial_filing as filing

    data = {"filings": [filing("2025-12-31", {"revenue": 100, "total_assets": 200})]}
    assert not sector_accounts_verified(data, "insurance_service")
    data["filings"][0]["business_profile"] = {"status": "supported", "profile": "insurance_service"}
    assert not sector_accounts_verified(data, "insurance_service")
    source = document("The company acts as an employing entity for the insurance group.")
    data["filings"][0].update(
        business_profile=classify_document(source).model_dump(),
        sha256=source["sha256"],
        document_identity=source["identity"],
    )
    assert sector_accounts_verified(data, "insurance_service")
    assert not sector_accounts_verified(data, "insurance_carrier")
    assert not sector_accounts_verified(data, "insurance_service", scope="group")
    data["filings"][0]["sha256"] = "b" * 64
    assert not sector_accounts_verified(data, "insurance_service")


@pytest.mark.parametrize("profile", INSURANCE_PROFILES)
def test_current_ratio_interpretation_only_for_service_company(profile):
    from fixture_accounts import analyse
    from fixture_accounts import financial_filing as filing

    f = filing("2025-12-31", {"current_assets": 112, "current_liabilities": 104})
    f["business_profile"] = {"profile": profile, "status": "supported"}
    text, _ = analyse(f)
    assert ("current ratio" in text) == (profile == "insurance_service")


def test_profile_note_retrieval_does_not_fabricate_insurance_ratios():
    from fixture_documents import note_document as doc

    from agent_ui.accounts_notes import extract_notes

    d = doc(
        [
            [
                (
                    140,
                    "The eligible own funds and solvency capital requirement are reported in the separate dated solvency report.",
                )
            ]
        ]
    )
    notes = extract_notes(d, "2026-03-28", "2025-03-29", "EXAMPLE LIMITED", "insurance_carrier")
    assert any(e["topic"] == "insurance_capital" for e in notes["excerpts"])
    assert not notes["pairs"]
    assert not any("wages" in gap or "lease maturity" in gap for gap in notes["gaps"])
