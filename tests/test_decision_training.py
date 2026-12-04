import json
from pathlib import Path

import pytest

from agent_ui.decision_evaluation import decision_prompt, options
from agent_ui.decision_training import check_separation, load_records

ROOT = Path(__file__).parent / "fixtures/decision_training"


def test_frozen_corpus_has_disjoint_sources_entities_and_states():
    records = [
        r
        for split in ("train", "validation", "test")
        for r in load_records(ROOT / f"{split}.json", split)
    ]
    check_separation(records)
    assert [sum(r.split == s for r in records) for s in ("train", "validation", "test")] == [
        32,
        8,
        14,
    ]
    assert sum(r.label_basis == "audit_post_action_rule" for r in records) == 2
    import hashlib

    manifest = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
    for split, metadata in manifest["splits"].items():
        assert (
            hashlib.sha256((ROOT / f"{split}.json").read_bytes()).hexdigest() == metadata["sha256"]
        )


@pytest.mark.parametrize("overlap", ["source", "entity", "state", "id"])
def test_cross_split_leakage_is_rejected(overlap):
    train = load_records(ROOT / "train.json", "train")[0]
    test = load_records(ROOT / "test.json", "test")[0].model_copy(deep=True)
    if overlap == "source":
        test.source_family = train.source_family
    elif overlap == "entity":
        test.entities = train.entities
    elif overlap == "state":
        test.case.state = train.case.state
    else:
        test.case.case_id = train.case.case_id
    with pytest.raises(ValueError, match="overlap|duplicate"):
        check_separation([train, test])


def test_training_cannot_load_test_as_validation_and_prompts_exclude_labels():
    with pytest.raises(ValueError, match="split"):
        load_records(ROOT / "test.json", "validation")
    record = load_records(ROOT / "train.json", "train")[0]
    allowed = list(reversed(options(record.case)))
    prompt = decision_prompt(record.case, allowed)
    assert record.case.rationale not in prompt and record.case.source_ref not in prompt
    assert f"A. {allowed[0]}:" in prompt  # Stop can occupy any letter position.
    with pytest.raises(ValueError):
        decision_prompt(record.case, allowed + ["stop"])
