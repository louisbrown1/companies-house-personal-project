import asyncio
from copy import deepcopy

import pytest

from agent_ui import evidence_gap_planner as planner
from agent_ui import gap_actions, planner_attempts
from agent_ui.peer_models import PeerReport


@pytest.fixture
def case(tmp_path, monkeypatch):
    monkeypatch.setenv("PLANNER_ATTEMPTS_PATH", str(tmp_path / "attempts.sqlite3"))
    monkeypatch.setenv("EVIDENCE_GAP_PLANNER_ENABLED", "1")
    pack = {"company_number": "01234567"}
    accounts = {
        "filings": [
            {
                "sha256": "a" * 64,
                "period": "2025-12-31",
                "url": "https://example.org/accounts.pdf",
                "document_identity": {"verified": True},
                "page_selection": {"selected_pages": [5, 6]},
            }
        ]
    }
    gaps = [planner.Gap(code="notes:cet1", description="Missing bank CET1", scope="company")]
    peers = PeerReport(sector="bank", runbook_sha256="test", selection_mode="explicit")
    return pack, accounts, peers, gaps


def record(case, status="no_gain"):
    basis = planner_attempts.retry_basis("retry_notes", *case)
    step = planner.PlannerStep(
        action="retry_notes",
        reason="test",
        before=case[3],
        after=case[3],
        status=status,
        detail={"new_evidence": 0},
    )
    store = planner_attempts.AttemptStore()
    store.record(basis, step)
    return store, basis


@pytest.mark.parametrize("change", ["sha", "period", "entity", "scope", "pages", "strategy"])
def test_new_source_target_or_strategy_unblocks_but_prose_does_not(case, monkeypatch, change):
    store, basis = record(case)
    assert store.exhausted(basis)
    case[3][0].description = "Reworded model rationale is not new evidence"
    case[1]["filings"][0]["url"] = "https://example.org/same-document-alias.pdf"
    assert store.exhausted(planner_attempts.retry_basis("retry_notes", *case))
    if change == "sha":
        case[1]["filings"][0]["sha256"] = "b" * 64
    elif change == "period":
        case[1]["filings"][0]["period"] = "2026-12-31"
    elif change == "entity":
        case[0]["company_number"] = "12345678"
    elif change == "scope":
        case[3][0].scope = "group"
    elif change == "pages":
        case[1]["filings"][0]["page_selection"]["selected_pages"].append(7)
    else:
        monkeypatch.setitem(planner_attempts.STRATEGIES, "retry_notes", "new-method-v2")
    assert not store.exhausted(planner_attempts.retry_basis("retry_notes", *case))


@pytest.mark.parametrize("status", ["failed", "timed_out", "running", "progress"])
def test_incomplete_or_productive_attempts_do_not_exhaust_source(case, status):
    store, basis = record(case, status)
    assert not store.exhausted(basis)


def test_target_subset_does_not_disguise_an_exhausted_retry(case):
    case[3].append(planner.Gap(code="notes:lcr", description="Missing LCR"))
    store, _ = record(case)
    case[3].pop()
    assert store.exhausted(planner_attempts.retry_basis("retry_notes", *case))
    case[3].append(planner.Gap(code="notes:nsfr", description="New NSFR target"))
    assert not store.exhausted(planner_attempts.retry_basis("retry_notes", *case))


def test_unrelated_page_changes_do_not_reopen_a_targeted_note(case):
    selection = case[1]["filings"][0]["page_selection"]
    selection["rounds"] = [{"retrieval": [{"field_id": "cet1", "pages": [5]}]}]
    store, _ = record(case)
    selection["selected_pages"].append(99)
    assert store.exhausted(planner_attempts.retry_basis("retry_notes", *case))
    selection["rounds"][0]["retrieval"][0]["pages"].append(7)
    assert not store.exhausted(planner_attempts.retry_basis("retry_notes", *case))


@pytest.mark.asyncio
async def test_second_report_skips_model_and_extraction_and_preserves_evidence(case, monkeypatch):
    from agent_ui.vega_advisor import VegaAdvice

    calls = []
    monkeypatch.setattr(planner, "gaps_for", lambda *args: deepcopy(case[3]))

    async def choose(*args):
        calls.append("choose")
        return "retry_notes", "Target the missing note"

    async def advice(*args):
        calls.append("advice")
        return VegaAdvice(status="disabled")

    async def execute(action, pack, accounts, peers, *args, **kwargs):
        calls.append("execute")
        return accounts, peers, {"new_evidence": 0}

    monkeypatch.setattr(planner, "choose_action", choose)
    monkeypatch.setattr(planner, "get_advice", advice)
    monkeypatch.setattr(gap_actions, "execute_action", execute)
    before = deepcopy(case[1])
    for attempt in range(2):
        accounts, _, audit = await planner.run_gap_planner(
            *case[:3], None, "bank", deadline=asyncio.get_running_loop().time() + 40
        )
        assert accounts == before
        if attempt:
            assert not audit.steps and len(audit.skipped_retries) == 1
            assert audit.stop_reason == "no_new_source_or_strategy"
            assert "Skipped retry notes" in "\n".join(planner.render_planner(audit.model_dump()))
    assert calls == ["advice", "choose", "execute"]


@pytest.mark.asyncio
async def test_blocked_retry_does_not_hide_new_regulatory_source(case, monkeypatch):
    record(case)
    monkeypatch.setattr(planner, "gaps_for", lambda *args: deepcopy(case[3]))
    monkeypatch.setattr(
        gap_actions, "fresh_regulatory_sources", lambda *args: ["https://example.org/new.pdf"]
    )

    async def choose(actions, *args):
        assert actions == ["supplemental_ratios"]
        return "stop", "Test menu only"

    monkeypatch.setattr(planner, "choose_action", choose)
    _, _, audit = await planner.run_gap_planner(
        *case[:3], None, "bank", deadline=asyncio.get_running_loop().time() + 40
    )
    assert audit.stop_reason == "model_stopped" and len(audit.skipped_retries) == 1
