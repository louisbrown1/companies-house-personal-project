import json
from collections import Counter
from pathlib import Path

import pytest

from agent_ui.decision_laya_training import prepare, training_rows
from agent_ui.decision_training import load_records

FIXTURES = Path(__file__).parent / "fixtures/decision_training"


def test_training_targets_follow_actions_across_all_positions_without_leaking_labels():
    record = load_records(FIXTURES / "train.json", "train")[0]
    rows = training_rows([record])
    actions = list(rows[0]["questions"]["action"]["criteria"])
    assert len(rows) == len(actions)
    for row in rows:
        assert sum(row["gold"]["action"]["probabilities"].values()) == pytest.approx(1)
        positive = {a for a, p in row["gold"]["action"]["probabilities"].items() if p}
        assert positive == set(record.case.expected_actions)
        assert set(row) == {"state", "questions", "gold"}
        assert set(row["state"]) == {"evidence_state", "seconds_remaining"}
    for position in range(len(actions)):
        assert Counter(
            list(r["questions"]["action"]["criteria"])[position] for r in rows
        ) == Counter(actions)
    record.case = record.case.model_copy(update={"seconds_remaining": 1})
    assert training_rows([record]) == []


def test_training_refuses_test_split_and_cross_split_entity_overlap(tmp_path):
    with pytest.raises(ValueError, match="split"):
        prepare(FIXTURES / "train.json", FIXTURES / "test.json")
    train = load_records(FIXTURES / "train.json", "train")
    validation = load_records(FIXTURES / "validation.json", "validation")
    validation[0].entities = train[0].entities
    path = tmp_path / "validation.json"
    path.write_text(json.dumps([r.model_dump() for r in validation]), encoding="utf-8")
    with pytest.raises(ValueError, match="overlap"):
        prepare(FIXTURES / "train.json", path)
