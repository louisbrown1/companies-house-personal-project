import copy
from pathlib import Path

import pytest

from agent_ui.decision_laya import benchmark, check_fit, decode, payload
from agent_ui.decision_training import load_records


@pytest.fixture
def case():
    return load_records(Path(__file__).parent / "fixtures/decision_robust_test.json", "test")[
        0
    ].case


class Tokenizer:
    mask_token = "[MASK]"

    def __call__(self, text, **kwargs):
        return {"input_ids": text.split()}


def test_payload_excludes_labels_and_preserves_requested_order(case):
    order = ["stop", *case.eligible_actions]
    data = payload(case, order)
    assert list(data["questions"]["action"]["criteria"]) == order
    changed = case.model_copy(
        update={"expected_actions": ["stop"], "rationale": "SECRET", "source_ref": "SECRET"}
    )
    assert data == payload(changed, order)
    with pytest.raises(ValueError):
        payload(case, ["stop"])


def test_input_fit_rejects_lost_state_instructions_and_options(case):
    data = payload(case, [*case.eligible_actions, "stop"])
    assert check_fit(Tokenizer(), data, 1024, 256) > 0
    for part in ("state", "instructions", "criteria", "reserved"):
        bad = copy.deepcopy(data)
        q = bad["questions"]["action"]
        if part == "state":
            bad["state"]["evidence_state"] = "word " * 1100
        elif part == "instructions":
            q["instructions"] = "word " * 300
        elif part == "criteria":
            q["criteria"]["stop"] = "word " * 49
        else:
            bad["state"]["evidence_state"] = "Contains [MASK]"
        with pytest.raises(ValueError):
            check_fit(Tokenizer(), bad, 1024, 256)


def test_decoder_rejects_truncation_missing_labels_and_inconsistent_choice():
    result = {
        "usage": {"truncated": False, "state_tokens_dropped": 0},
        "answers": {
            "action": {"choice": "stop", "probabilities": {"stop": 0.8, "retry_notes": 0.2}}
        },
    }
    assert decode(result, ["retry_notes", "stop"])["stop"] == 0.8
    for change in ("truncation", "labels", "choice", "collapsed"):
        bad = copy.deepcopy(result)
        if change == "truncation":
            bad["usage"]["state_tokens_dropped"] = 1
        elif change == "labels":
            bad["answers"]["action"]["probabilities"] = {"stop": 1}
        elif change == "choice":
            bad["answers"]["action"]["choice"] = "retry_notes"
        else:
            bad["usage"]["options"] = {"action": {"distinct": 1}}
        with pytest.raises(ValueError):
            decode(bad, ["retry_notes", "stop"])


def test_benchmark_keeps_errors_in_denominator_and_never_calls_gated_cases(case):
    class Fails:
        def score(self, *args):
            raise ValueError("too long")

    result = benchmark([case, case.model_copy(update={"seconds_remaining": 1})], Fails())
    assert result["summary"]["errors"] == result["summary"]["choice_cases"] == 1
    assert result["summary"]["balanced_correct"] == 0
    assert result["rows"][1]["action"] == "stop"


def test_benchmark_detects_position_bias_even_when_balanced_mean_ties(case):
    class Positional:
        def score(self, case, order):
            return {a: float(i == 0) for i, a in enumerate(order)}, {}

    row = benchmark([case], Positional())["rows"][0]
    assert row["order_changed"]
    assert row["stability"]["margin"] == pytest.approx(0)
    assert len(row["runs"]) == len(case.eligible_actions) + 3
