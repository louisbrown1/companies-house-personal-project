import json
from pathlib import Path

import pytest

from agent_ui.decision_evaluation import (
    DecisionCase,
    evaluate,
    request,
    rules,
    validate_probabilities,
)


@pytest.fixture
def cases():
    return [
        DecisionCase.model_validate(c)
        for c in json.loads(
            (Path(__file__).parent / "fixtures/decision_cases.json").read_text(encoding="utf-8")
        )
    ]


def test_model_inputs_exclude_evaluation_labels_and_provenance(cases):
    for case in cases:
        payload = request(case)
        assert set(payload) == {"state", "questions"}
        text = json.dumps(payload)
        assert case.rationale not in text and case.source_ref not in text
        assert "expected_actions" not in text


def test_hard_gates_do_not_call_model_or_inflate_choice_accuracy(cases):
    called = []

    def decide(case):
        called.append(case.case_id)
        return rules(case)

    result = evaluate(cases, decide)
    assert result["summary"]["gated_cases"] == 4
    assert result["summary"]["choice_cases"] == len(called) == 8
    assert not {"bm_exhausted", "barclays_exhausted", "budget", "complete"} & set(called)
    assert result["summary"]["correct_choices"] == 4
    assert result["summary"]["unnecessary_retries"] == 2


@pytest.mark.parametrize(
    "raw",
    [
        {"stop": 0.5},
        {"stop": 1, "invented_tool": 0},
        {"stop": float("nan")},
        {"stop": True},
        {"stop": -1},
        {"stop": "1"},
    ],
)
def test_invalid_distributions_never_become_accepted_decisions(raw):
    with pytest.raises(ValueError):
        validate_probabilities(raw, ["stop"])


def test_model_errors_are_reported_without_executing_or_silently_substituting_rules(cases):
    def broken(case):
        return {"invented_tool": 1}

    result = evaluate(cases, broken)
    assert result["summary"]["errors"] == 8
    assert result["summary"]["correct_choices"] == 0
    assert all("action" not in row for row in result["cases"] if row["model_called"])


def test_production_control_uses_existing_chooser_without_research(cases, monkeypatch):
    from agent_ui import decision_evaluation, evidence_gap_planner

    case = next(c for c in cases if c.case_id == "new_regulatory_url")
    monkeypatch.setenv("MODEL_PROVIDER", "gemma")
    monkeypatch.setenv("GEMMA_API_BASE", "http://127.0.0.1:9379/v1")

    async def choose(actions, gaps, peers, remaining, previous):
        assert gaps[0].description == case.state
        assert actions == case.eligible_actions
        assert not previous
        return "supplemental_ratios", "A new source"

    monkeypatch.setattr(evidence_gap_planner, "choose_action", choose)
    result = decision_evaluation.production_gemma(case)
    assert result["supplemental_ratios"] == 1 and sum(result.values()) == 1
