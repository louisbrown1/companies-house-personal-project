import asyncio
import json
from decimal import Decimal

import pytest
from fixture_credit import COMPANY, FACILITY, assessment, comparative, row

from agent_ui import memo_context as context
from agent_ui.credit_memo_inputs import EvidenceReview
from agent_ui.credit_report import amount_text
from agent_ui.structured_model import ModelResponse


def case():
    now = row("ev_1", "2025-04-30", 93309)
    prior = comparative("ev_2", "2024-04-30", 73255, "2025-04-30")
    for r in (now, prior):
        r.update(metric="cash", scale=1, excerpt="Cash | " + r["value"])
    note = dict(
        id="ev_3",
        kind="note",
        metric="director_loans",
        scope="company",
        period="2025-04-30",
        url=now["url"],
        excerpt="Loans to directors remained outstanding at the year end.",
        page=7,
    )
    rows = [now, prior, note]
    reviews = {r["id"]: EvidenceReview(status="confirmed") for r in rows}
    a = assessment(rows, reviews=reviews)
    return rows, reviews, a


def packages(rows, reviews, a):
    return context.build_packages(COMPANY, FACILITY, a, rows, reviews)


def compact_response(raw, packages):
    return {
        "selections": [
            next(i for i, point in enumerate(p.points) if point.id == raw[p.section][0])
            for p in packages
            if len(p.points) > 1
        ]
    }


def test_reviewed_context_preserves_precision_movements_and_explicit_performance_gap():
    rows, reviews, a = case()
    items = packages(rows, reviews, a)
    liquidity = next(p for p in items if p.section == "liquidity")
    assert any("£20,054" in p.text and p.kind == "movement" for p in liquidity.points)
    assert any(p.kind == "note" and p.evidence_ids == ["ev_3"] for p in liquidity.points)
    performance = next(p for p in items if p.section == "financial_performance")
    assert any(
        "Balance-sheet cash does not establish earnings" in p.text for p in performance.points
    )
    assert amount_text(Decimal("20054"), "GBP") == "£20,054"


@pytest.mark.parametrize("change", ["unreviewed", "excluded", "group", "period", "filing"])
def test_notes_cannot_cross_review_scope_period_or_source_boundaries(change):
    rows, reviews, a = case()
    if change == "unreviewed":
        reviews.pop("ev_3")
    elif change == "excluded":
        reviews["ev_3"] = EvidenceReview(status="excluded", reason="Not accepted")
    elif change == "group":
        rows[-1]["scope"] = "group"
    elif change == "period":
        rows[-1]["period"] = "2023-04-30"
    else:
        rows[-1]["url"] = "https://example.com/other-filing"
    assert not any(
        "ev_3" in p.evidence_ids
        for s in packages(rows, reviews, a)
        if s.scope == "company"
        for p in s.points
    )


def test_corrected_values_and_group_figures_stay_in_their_own_context():
    rows, reviews, _ = case()
    reviews["ev_1"] = EvidenceReview(
        status="corrected", corrected_value=95000, reason="Checked source"
    )
    group = {**rows[0], "id": "ev_4", "scope": "group", "value": "999999"}
    rows.append(group)
    reviews["ev_4"] = EvidenceReview(status="confirmed")
    a = assessment(rows, reviews=reviews)
    p = packages(rows, reviews, a)
    assert any("£95,000" in point.text for s in p if s.section == "liquidity" for point in s.points)
    assert not any(
        "ev_4" in point.evidence_ids for s in p if s.scope == "company" for point in s.points
    )
    assert any("ev_4" in point.evidence_ids for s in p if s.scope == "group" for point in s.points)


def test_bounds_reserve_note_and_gap_and_record_omissions():
    p = context.SectionContext(section="liquidity", scope="company", company_number="01234567")
    candidates = [context.ContextPoint(id=str(i), kind="figure", text="x" * 600) for i in range(30)]
    candidates += [
        context.ContextPoint(id="note", kind="note", text="Related context only."),
        context.ContextPoint(id="gap", kind="gap", text="Forecast missing."),
    ]
    context.trim(p, candidates)
    assert len(json.dumps(context.wire(p), ensure_ascii=False)) <= context.PACKAGE_LIMIT
    assert {"note", "gap"} <= {x.kind for x in p.points}
    assert p.omitted_points > 0


@pytest.mark.parametrize("explanation", ["movement", "note"])
def test_sector_finding_keeps_explanation_in_bounded_default_and_model_selection(explanation):
    package = context.SectionContext(section="means", scope="company", company_number="01234567")
    candidates = [
        context.ContextPoint(
            id="ratio",
            kind="finding",
            text="Accounting equity/assets is 6.65%; not regulatory capital.",
        ),
        context.ContextPoint(
            id="why",
            kind=explanation,
            text="Equity rose from retained earnings; the source does not establish available cash.",
        ),
        context.ContextPoint(
            id="gap", kind="gap", text="Reviewed capital requirements are missing."
        ),
    ]
    candidates += [
        context.ContextPoint(id=f"extra{i}", kind="figure", text="Other figure. " * 30)
        for i in range(20)
    ]
    context.trim(package, candidates)
    assert len(json.dumps(context.wire(package))) <= context.PACKAGE_LIMIT
    assert set(context.default_selection(package)) == {"ratio", "why", "gap"}
    assert set(context.validate_selections({"means": ["ratio"]}, [package])["means"]) == {
        "ratio",
        "why",
        "gap",
    }


def test_forecast_already_reviewed_is_not_described_as_missing():
    from fixture_credit import case as repayment_case

    rows, reviews, a = case()
    facility = FACILITY.model_copy(update={"repayment_case": repayment_case()})
    p = context.build_packages(COMPANY, facility, a, rows, reviews)
    assert not any(
        "Obtain current cash-flow forecasts" in point.text for s in p for point in s.points
    )


@pytest.mark.parametrize("bad", ["unknown", "duplicate", "section"])
def test_model_cannot_inject_points_duplicate_them_or_move_them_between_sections(bad):
    rows, reviews, a = case()
    p = [s for s in packages(rows, reviews, a) if s.points]
    selected = {s.section: context.default_selection(s) for s in p}
    if bad == "unknown":
        selected["liquidity"] = ["invented"]
    elif bad == "duplicate":
        selected["liquidity"] = [p[0].points[0].id] * 2
    else:
        selected["liquidity"] = [p[0].points[0].id]
    with pytest.raises(ValueError):
        context.validate_selections(selected, p)


@pytest.mark.parametrize("mode", ["success", "bad_json", "timeout", "truncated"])
def test_model_selection_is_bounded_with_safe_fallback_and_never_changes_decision(
    monkeypatch, mode
):
    from agent_ui import model_config, structured_model

    rows, reviews, a = case()
    p = packages(rows, reviews, a)
    before = a.recommendation
    monkeypatch.setenv("MEMO_CONTEXT_MODEL_ENABLED", "1")
    monkeypatch.setattr(model_config, "agent_model", lambda: "test")

    async def response(model, request, **kwargs):
        assert len(request.contents[0].parts[0].text) <= context.PROMPT_LIMIT
        assert request.config.max_output_tokens == 700
        if mode == "timeout":
            raise TimeoutError()
        raw = {s.section: context.default_selection(s) for s in p if s.points}
        return ModelResponse(
            "bad" if mode == "bad_json" else json.dumps(compact_response(raw, p)),
            "MAX_TOKENS" if mode == "truncated" else "STOP",
            {},
        )

    monkeypatch.setattr(structured_model, "model_response", response)
    audit = asyncio.run(context.select_sections(p, FACILITY))
    assert audit.status == ("selected" if mode == "success" else "fallback")
    if mode != "timeout":
        assert audit.raw_response and audit.finish_reason
    if mode != "success":
        assert audit.defaulted_sections
    for s in p:
        if any(x.kind == "gap" for x in s.points):
            assert any(x.id in audit.selections[s.section] for x in s.points if x.kind == "gap")
    context.apply_sections(a, audit)
    assert a.recommendation == before
    assert any("Balance-sheet cash" in x.text for x in a.credit_report.movements)


def test_graph_linked_notes_remain_context_and_must_match_the_filing():
    from agent_ui.evidence_graph import RelatedDisclosure

    rows, reviews, a = case()
    rows[-1]["metric"] = "special_funding_context"
    movement = a.financial_history.series[0].movements[-1]
    movement.related_disclosures = [
        RelatedDisclosure(
            evidence_id="ev_3",
            metric="special_funding_context",
            scope="company",
            period="2025-04-30",
            url=rows[-1]["url"],
            page=7,
            excerpt=rows[-1]["excerpt"],
            review_status="confirmed",
            relevance_score=1,
        )
    ]
    p = packages(rows, reviews, a)
    note = next(x for s in p if s.section == "liquidity" for x in s.points if x.kind == "note")
    assert note.graph_linked
    assert "not an established cause" in note.text
    rows[-1]["url"] = "https://example.com/wrong-filing"
    assert not any(
        x.kind == "note"
        for s in packages(rows, reviews, a)
        if s.section == "liquidity"
        for x in s.points
    )


def test_model_cannot_crowd_out_notes_with_duplicate_financial_context():
    rows, reviews, a = case()
    p = [s for s in packages(rows, reviews, a) if s.points]
    raw = {s.section: [x.id for x in s.points if x.kind in {"figure", "movement"}][:3] for s in p}
    selected = context.validate_selections(raw, p)
    liquidity = next(s for s in p if s.section == "liquidity")
    kinds = [x.kind for x in liquidity.points if x.id in selected["liquidity"]]
    assert "note" in kinds and "gap" in kinds
    assert sum(k in {"figure", "movement"} for k in kinds) == 1


def test_malformed_section_does_not_discard_valid_sibling_selections(monkeypatch):
    from agent_ui import model_config, structured_model

    rows, reviews, a = case()
    p = packages(rows, reviews, a)
    monkeypatch.setenv("MEMO_CONTEXT_MODEL_ENABLED", "1")
    monkeypatch.setattr(model_config, "agent_model", lambda: "test")
    valid = {s.section: context.default_selection(s) for s in p if s.points}
    raw = compact_response(valid, p)
    raw["selections"][0] = 999
    rejected = next(s.section for s in p if len(s.points) > 1)

    async def response(*args, **kwargs):
        return ModelResponse(json.dumps(raw), "STOP", {})

    monkeypatch.setattr(structured_model, "model_response", response)
    audit = asyncio.run(context.select_sections(p, FACILITY))
    assert audit.status == "partial"
    assert audit.rejected_sections == [rejected]
    assert audit.selections[rejected] == valid[rejected]
    assert all(audit.selections[s.section] == valid[s.section] for s in p if s.section != rejected)


@pytest.mark.parametrize("failure", ["whitespace_stop", "all_invalid"])
def test_stop_reason_does_not_make_invalid_output_success_and_capture_is_bounded(
    monkeypatch, failure
):
    from agent_ui import model_config, structured_model

    monkeypatch.setenv("MEMO_CONTEXT_MODEL_ENABLED", "1")

    rows, reviews, assessment = case()
    items = packages(rows, reviews, assessment)
    active = [p for p in items if len(p.points) > 1]
    raw = (
        '{"selections":[' + " \t" * 10000
        if failure == "whitespace_stop"
        else json.dumps({"selections": [999] * len(active)})
    )

    async def response(*args, **kwargs):
        return ModelResponse(raw, "STOP", {"candidates_token_count": 700})

    monkeypatch.setattr(model_config, "agent_model", lambda: "test")
    monkeypatch.setattr(structured_model, "model_response", response)
    audit = asyncio.run(context.select_sections(items, FACILITY))
    assert audit.status == "fallback"
    assert audit.finish_reason == "STOP"
    assert audit.raw_response == raw[:16000]
    assert audit.raw_response_clipped == (len(raw) > 16000)
    assert set(audit.defaulted_sections) == {p.section for p in active}


def test_shortened_source_excerpt_does_not_turn_a_truncated_amount_into_a_fact():
    rows, reviews, a = case()
    rows[-1]["excerpt"] = "word " * 43 + "9,123,456.78 outstanding at the year end."
    p = packages(rows, reviews, a)
    note = next(x for s in p if s.section == "liquidity" for x in s.points if x.kind == "note")
    assert "[excerpt shortened]" in note.text
    assert "9,123" not in note.text


def test_campari_context_deduplicates_registry_details_and_retains_all_requirements():
    _, _, a = case()
    before = list(a.campari.character.missing_information)
    package = context.SectionContext(
        section="character",
        scope="company",
        company_number=COMPANY["company_number"],
        points=[
            context.ContextPoint(
                id="finding",
                kind="finding",
                text="Registered PSC: Owner (ownership-of-shares-25-to-50-percent). Ownership is not support.",
                evidence_ids=["registry_a", "registry_b"],
            ),
            context.ContextPoint(
                id="note", kind="note", text="Duplicate owner detail.", evidence_ids=["registry_a"]
            ),
            context.ContextPoint(id="gap", kind="gap", text="Outstanding: repeated requirement."),
        ],
    )
    context.apply_sections(
        a,
        context.MemoContext(
            packages=[package], selections={"character": ["finding", "note", "gap"]}
        ),
    )
    w = a.campari.character.writeup
    narrative = " ".join(p.text for p in w.paragraphs)
    assert "ownership of shares of more than 25% but no more than 50%" in narrative
    assert "ownership-of-shares" not in narrative
    assert "Duplicate owner detail" not in narrative
    assert "Outstanding: repeated" not in narrative
    assert sum(p.label == "What informs the assessment" for p in w.paragraphs) == 1
    assert all(gap in narrative for gap in before)
    assert w.evidence_ids == ["registry_a", "registry_b"]
    assert a.recommendation == "Defer pending information"
