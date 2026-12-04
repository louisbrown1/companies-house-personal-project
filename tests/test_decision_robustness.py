from collections import Counter
from pathlib import Path

import pytest

from agent_ui import decision_robustness as robust
from agent_ui.decision_evaluation import DecisionCase


def test_balanced_orders_ignore_input_order_and_cover_every_position():
    actions = ["retry_figures", "retry_notes", "stop"]
    orders = robust.balanced_orders(actions)
    assert orders == robust.balanced_orders(list(reversed(actions)))
    for column in zip(*orders):
        assert Counter(column) == Counter(actions)
    with pytest.raises(ValueError):
        robust.balanced_orders(["stop", "stop"])


def test_position_only_model_is_uncertain_but_semantic_agreement_can_be_accepted():
    actions = ["retry_notes", "stop", "retry_figures"]
    positional = [
        {a: 0.8 if i == 0 else 0.1 for i, a in enumerate(order)}
        for order in robust.balanced_orders(actions)
    ]
    result = robust.aggregate(actions, positional)
    assert list(result.probabilities.values()) == pytest.approx([1 / 3] * 3)
    policy = robust.StabilityPolicy(enabled=True, minimum_agreement=0.75, minimum_margin=0.1)
    assert not robust.accepts(result, policy)
    semantic = [
        {a: 0.8 if a == "retry_notes" else 0.1 for a in order}
        for order in robust.balanced_orders(actions)
    ]
    good = robust.aggregate(actions, semantic)
    assert good.action == "retry_notes" and good.agreement == 1
    assert robust.accepts(good, policy)
    assert not robust.accepts(good, robust.StabilityPolicy())


def test_partial_or_malformed_order_results_cannot_be_accepted():
    with pytest.raises(ValueError):
        robust.aggregate(["stop", "retry_notes"], [{"stop": 1, "retry_notes": 0}])
    with pytest.raises(ValueError):
        robust.aggregate(["stop"], [{"invented_action": 1}])


def test_validation_policy_requires_at_least_two_correct_accepts():
    result = robust.aggregate(["stop", "retry_notes"], [{"stop": 0.9, "retry_notes": 0.1}] * 2)
    assert not robust.choose_policy([(result, ["stop"])]).enabled
    assert not robust.choose_policy([(result, ["retry_notes"])] * 2).enabled
    assert robust.choose_policy([(result, ["stop"])] * 2).enabled


def test_unstable_or_failed_small_decision_defers_and_fallback_failure_propagates(monkeypatch):
    case = DecisionCase(
        case_id="test",
        provenance="regression_scenario",
        source_ref="test",
        state="Missing note",
        eligible_actions=["retry_notes"],
        seconds_remaining=90,
        expected_actions=["retry_notes"],
        rationale="test",
    )

    def broken(*args):
        raise ValueError("invalid model output")

    monkeypatch.setattr(robust, "score_orders", broken)
    calls = []

    def fallback(case):
        calls.append(case.case_id)
        return {"retry_notes": 1, "stop": 0}

    selector = robust.RobustSelector(None, robust.StabilityPolicy(enabled=True), fallback)
    assert selector(case)["retry_notes"] == 1 and calls == ["test"]
    assert selector.audit[0]["fallback_called"] and not selector.audit[0]["accepted_small"]
    assert selector.audit[0]["small_error"] == "ValueError"
    uncertain = robust.aggregate(["retry_notes", "stop"], [{"retry_notes": 0.5, "stop": 0.5}] * 2)
    monkeypatch.setattr(robust, "score_orders", lambda *_: uncertain)
    assert selector(case)["retry_notes"] == 1
    assert "small_error" not in selector.audit[-1]
    selector.fallback = broken
    with pytest.raises(ValueError):
        selector(case)

    def forbidden(*args):
        pytest.fail("Disabled policies and hard gates must not call the small model")

    monkeypatch.setattr(robust, "score_orders", forbidden)
    selector.policy = robust.StabilityPolicy()
    selector.fallback = fallback
    assert selector(case)["retry_notes"] == 1
    selector.fallback = forbidden
    assert selector(case.model_copy(update={"seconds_remaining": 5})) == {"stop": 1}
    assert selector.audit[-1]["gated"] and not selector.audit[-1]["fallback_called"]


def test_fresh_holdout_is_disjoint_from_previous_development_cases():
    from agent_ui.decision_training import check_separation, load_records

    fixtures = Path(__file__).parent / "fixtures"
    development = [
        r
        for split in ("train", "validation", "test")
        for r in load_records(fixtures / "decision_training" / f"{split}.json", split)
    ]
    development = [
        r.model_copy(update={"split": "train"}) if r.split == "test" else r for r in development
    ]
    fresh = load_records(fixtures / "decision_robust_test.json", "test")
    assert len(fresh) == 18
    check_separation(development + fresh)
