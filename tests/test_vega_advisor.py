import asyncio
from types import SimpleNamespace

import httpx
import pytest
from pydantic import ValidationError

from agent_ui import evidence_gap_planner as planner
from agent_ui import gap_actions, peer_discovery
from agent_ui import vega_advisor as advisor
from agent_ui.peer_models import PeerReport
from agent_ui.vega_advisor_server import AdvisorRequest, decide


def test_live_state_preserves_target_scope_and_completed_outcomes_as_text():
    gap = planner.Gap(
        code="figure:deposit",
        description="Company deposits are missing.",
        company_number="00123456",
        scope="company",
        period="2025-12-31",
        metric="customer_deposits",
        source_pages=[12],
    )
    step = planner.PlannerStep(
        action="retry_figures",
        reason="read source",
        before=[gap],
        after=[gap],
        status="no_gain",
        detail={"reason": "No new source or strategy"},
    )
    state = advisor.evidence_state([gap], [step])
    for part in (
        gap.description,
        "00123456",
        "scope=company",
        "2025-12-31",
        "source_pages=[12]",
        "no_gain",
        "No new source or strategy",
    ):
        assert part in state
    assert '"gaps"' not in state and "null" not in state


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["disabled", "remote", "invalid", "error", "valid"])
async def test_advice_transport_is_local_optional_and_validated(monkeypatch, case):
    monkeypatch.setenv("VEGA_PLANNER_MODE", "off" if case == "disabled" else "advisor")
    monkeypatch.setenv(
        "VEGA_ADVISOR_URL", "https://example.com" if case == "remote" else "http://127.0.0.1:9380"
    )
    called = []

    async def post(self, url, **kwargs):
        called.append(url)
        if case == "error":
            raise httpx.ReadTimeout("test timeout")
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={
                "status": "ok",
                "action": "retry_peer" if case == "invalid" else "retry_notes",
                "policy": "test-head",
                "calibrated": False,
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    result = await advisor.get_advice(["retry_notes"], [], 100, [])
    assert (
        result.status
        == {
            "disabled": "disabled",
            "remote": "invalid",
            "invalid": "unavailable",
            "error": "unavailable",
            "valid": "ok",
        }[case]
    )
    assert bool(called) == (case not in {"disabled", "remote"})


@pytest.mark.asyncio
async def test_advice_cancellation_propagates(monkeypatch):
    monkeypatch.setenv("VEGA_PLANNER_MODE", "advisor")
    monkeypatch.setenv("VEGA_ADVISOR_URL", "http://127.0.0.1:9380")

    async def post(*args, **kwargs):
        raise asyncio.CancelledError

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    with pytest.raises(asyncio.CancelledError):
        await advisor.get_advice(["retry_notes"], [], 100, [])


def test_server_enforces_eligible_review_only_head_and_complete_input():
    request = AdvisorRequest(state="unread note", actions=["retry_notes"], remaining=100)

    def prepare(case, order):
        assert order == ["retry_notes", "stop"]
        assert case.state == request.state
        return {"state": case.state, "questions": {}}, 50

    raw = {
        "usage": {"input_tokens": 50},
        "answers": {
            "action": {
                "choice": "retry_notes",
                "probabilities": {"retry_notes": 0.8, "stop": 0.2},
                "route": "review",
            }
        },
    }
    model = SimpleNamespace(prepare=prepare, agent=SimpleNamespace(predict=lambda *a, **k: raw))
    assert decide(model, request, "hash")["action"] == "retry_notes"
    raw["answers"]["action"]["route"] = "auto"
    with pytest.raises(ValueError, match="review-only"):
        decide(model, request, "hash")
    with pytest.raises(ValidationError):
        AdvisorRequest(state="gap", actions=["stop"], remaining=100)


@pytest.mark.asyncio
@pytest.mark.parametrize("proposed", ["retry_notes", "stop", None])
@pytest.mark.parametrize("gain", [0, 1])
async def test_gemma_final_choice_and_validated_outcome_are_audited(monkeypatch, proposed, gain):
    monkeypatch.setenv("EVIDENCE_GAP_PLANNER_ENABLED", "1")
    monkeypatch.setattr(planner, "retry_basis", lambda *a: None)
    accounts = {
        "filings": [
            {
                "period": "2025-12-31",
                "banking": True,
                "document_identity": {"verified": True},
                "page_selection": {"missing_validated_fields": ["cet1"]},
                "banking_notes": {"metrics": []},
            }
        ]
    }
    peers = PeerReport(sector="bank", runbook_sha256="test", selection_mode="explicit")

    async def advice(*args):
        return advisor.VegaAdvice(
            status="ok" if proposed else "unavailable",
            action=proposed,
            policy="hash" if proposed else None,
        )

    async def ask(schema, prompt, **kwargs):
        assert ("vega_proposal" in prompt) == bool(proposed)
        return schema(action="retry_notes", reason="Read the outstanding note")

    async def execute(action, pack, account_copy, peer_copy, *args, **kwargs):
        assert action == "retry_notes"  # Gemma may reject Vega's stop proposal.
        account_copy["filings"][0]["banking_notes"]["metrics"] = (
            [{"metric": "cet1", "scope": "company", "period": "2025-12-31"}] if gain else []
        )
        return account_copy, peer_copy, {"new_evidence": gain}

    monkeypatch.setattr(planner, "get_advice", advice)
    monkeypatch.setattr(peer_discovery, "ask_model", ask)
    monkeypatch.setattr(gap_actions, "execute_action", execute)
    _, _, audit = await planner.run_gap_planner(
        {}, accounts, peers, None, "bank", deadline=asyncio.get_running_loop().time() + 100
    )
    decision = audit.vega_decisions[0]
    assert decision.gemma_action == "retry_notes" and decision.step_index == 0
    assert decision.advice.action == proposed
    assert audit.steps[0].status == ("progress" if gain else "no_gain")
    assert bool(audit.remaining_gaps) == (not gain)
    assert "Research decision review" in "\n".join(planner.render_planner(audit.model_dump()))
    assert advisor.advice_context.get() is None


@pytest.mark.asyncio
async def test_budget_gate_prevents_advisor_and_gemma_calls(monkeypatch):
    monkeypatch.setenv("EVIDENCE_GAP_PLANNER_ENABLED", "1")

    async def fail(*args):
        pytest.fail("No model call permitted")

    monkeypatch.setattr(planner, "get_advice", fail)
    monkeypatch.setattr(planner, "choose_action", fail)
    _, _, audit = await planner.run_gap_planner(
        {},
        {},
        PeerReport(sector="bank", runbook_sha256="test"),
        None,
        "bank",
        deadline=asyncio.get_running_loop().time() - 1,
    )
    assert audit.stop_reason == "budget_exhausted" and not audit.vega_decisions


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [False, True])
async def test_vega_cannot_execute_without_gemma_approval_and_context_is_reset(
    monkeypatch, failure
):
    monkeypatch.setenv("EVIDENCE_GAP_PLANNER_ENABLED", "1")

    async def advice(*args):
        return advisor.VegaAdvice(status="ok", action="alternative_peers", policy="hash")

    async def choose(*args):
        assert advisor.advice_context.get().action == "alternative_peers"
        if failure:
            raise TimeoutError
        return "stop", "No useful lead"

    async def execute(*args, **kwargs):
        pytest.fail("Vega proposal alone must never execute")

    monkeypatch.setattr(planner, "get_advice", advice)
    monkeypatch.setattr(planner, "choose_action", choose)
    monkeypatch.setattr(gap_actions, "execute_action", execute)
    _, _, audit = await planner.run_gap_planner(
        {},
        {},
        PeerReport(sector="bank", runbook_sha256="test"),
        None,
        "bank",
        deadline=asyncio.get_running_loop().time() + 100,
    )
    assert not audit.steps
    assert audit.vega_decisions[0].gemma_action == (None if failure else "stop")
    assert audit.vega_decisions[0].error == ("TimeoutError" if failure else None)
    assert advisor.advice_context.get() is None
