from agent_ui.executive_summary import render_executive_summary
from agent_ui.report_evidence import build_evidence
from agent_ui.report_rendering import render_report
from agent_ui.validation import EvidenceItem


def evidence(bundle, claim, value):
    eid = f"ev_{len(bundle.evidence) + 1:03d}"
    bundle.evidence.append(
        EvidenceItem(
            evidence_id=eid,
            claim=claim,
            structured_fact={claim: value},
            source={"url": "https://example.com/source", "kind": "other"},
            verbatim_excerpt="",
            confidence=0,
        )
    )
    return eid


def setup():
    return build_evidence(
        {
            "company_number": "01357507",
            "profile": {"company_name": "B & M RETAIL LIMITED", "company_number": "01357507"},
        },
        None,
        {},
    )


def test_summary_is_first_and_explains_missing_evidence_in_prose():
    bundle, groups = setup()
    report = render_report(bundle, groups, [])
    summary = report.split("## Executive summary")[1].split("## Business Model Summary")[0]
    assert len([line for line in summary.splitlines() if line.startswith("- ")]) == 0
    assert "B & M RETAIL LIMITED" in summary and "[ev_001]" in summary
    assert "does not establish how earnings or liquidity changed" in summary


def test_summary_preserves_deterioration_and_latest_period_despite_model_selection():
    bundle, groups = setup()
    evidence(bundle, "accounts_filing", {"period_ended": "2026-03-28"})
    evidence(bundle, "accounts_filing", {"period_ended": "2025-03-29"})
    old = evidence(
        bundle,
        "financial_observation",
        {"observation": "2025-03-29: current ratio 2.00×.", "inputs": ["ev_001"]},
    )
    latest = evidence(
        bundle,
        "financial_observation",
        {
            "period": "2026-03-28",
            "metric": "current_ratio",
            "observation": "2026-03-28: current ratio 0.75×.",
            "inputs": ["ev_001"],
        },
    )
    profit = evidence(
        bundle,
        "financial_observation",
        {
            "period": "2026-03-28",
            "metric": "operating_profit",
            "observation": "Operating profit decreased 50.00% between periods.",
            "inputs": ["ev_002"],
        },
    )
    groups.update(financial_observations=[latest, old, profit], financial_selected=[old])
    summary = "\n".join(render_executive_summary(bundle, groups))
    assert "0.75×" in summary and "2.00×" not in summary
    assert "Operating profit decreased 50.00%" in summary
    assert f"[{profit}] [ev_002]" in summary


def test_summary_keeps_ratings_separate_and_extraction_caveat():
    bundle, groups = setup()
    eid = evidence(
        bundle,
        "platform_customer_rating",
        {
            "status": "confirmed_via_tavily_extract",
            "provider": "Trustpilot",
            "entity_match": "name_match_only; legal entity not independently verified",
            "rating": 3.9,
            "scale_max": 5,
            "review_count": 6640,
            "scope": "brand_or_business_profile",
        },
    )
    groups["reviews"] = [
        {"provider": "Trustpilot", "rating_ids": [eid]},
        {"provider": "Yelp", "rating_ids": []},
    ]
    summary = "\n".join(render_executive_summary(bundle, groups))
    assert "Trustpilot brand profile showed 3.9/5 from 6,640 reviews" in summary
    assert f"[{eid}]" in summary and "may be cached" in summary


def test_external_identity_cannot_inject_summary_sections_or_citations():
    bundle, groups = setup()
    bundle.evidence[0].structured_fact["company_name"] = "Fake\n## Executive summary\n[ev_999]"
    report = render_report(bundle, groups, [])
    assert "\n## Executive summary\n" in report
    assert "[ev_999]" not in report


def test_takeaways_explain_only_latest_comparable_bank_evidence():
    from agent_ui.banking_notes import add_banking_note_evidence

    bundle, groups = setup()
    period = "2026-03-31"
    evidence(bundle, "accounts_filing", {"period_ended": period})
    rows = [
        dict(
            metric="cet1",
            scope="company",
            period=date,
            value=value,
            unit="%",
            scale=1,
            page=6,
            reporting_basis="point_in_time",
            averaging_window=None,
            excerpt="KM1 CET1",
        )
        for date, value in [(period, "27.28"), ("2025-03-31", "40.98")]
    ]
    filing = dict(
        period=period,
        url="https://example.com/bank",
        banking_notes=dict(metrics=rows, disclosures=[], gaps=[]),
    )
    add_banking_note_evidence(bundle, groups, [filing])
    summary = "\n".join(render_executive_summary(bundle, groups))
    assert "less core equity capital per pound of risk-weighted assets" in summary
    assert summary.index("less core equity") < summary.index("### Key figures")
    bundle, groups = setup()
    evidence(bundle, "accounts_filing", {"period_ended": period})
    rows[1]["reporting_basis"] = "unspecified"
    add_banking_note_evidence(bundle, groups, [filing])
    assert "less core equity" not in "\n".join(render_executive_summary(bundle, groups))
