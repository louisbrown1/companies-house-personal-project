import hashlib
import json
from collections import Counter
from pathlib import Path


def test_company_network_decision_splits_are_complete_and_keep_labels_out_of_inputs():
    root = Path(__file__).parent / "fixtures" / "company_network_decisions"
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    case_ids, questions, states = set(), set(), set()
    for split, expected_count in (("train", 50), ("test", 10)):
        inventory = manifest["splits"][split]
        files = sorted((root / split).glob("*.json"))
        assert len(files) == inventory["files"] == expected_count
        assert {path.name for path in files} == set(inventory["sha256"])
        labels, answer_positions = Counter(), set()
        for path in files:
            raw = path.read_bytes()
            assert hashlib.sha256(raw).hexdigest() == inventory["sha256"][path.name]
            record = json.loads(raw)
            assert record["case_id"] == path.stem and record["case_id"] not in case_ids
            assert record["split"] == split and record["provenance"] == "synthetic"
            case_ids.add(record["case_id"])
            assert set(record["input"]) == {"state", "questions"}
            state = record["input"]["state"]
            assert set(state) == {"question", "evidence_state", "seconds_remaining"}
            assert state["question"] not in questions and state["evidence_state"] not in states
            questions.add(state["question"])
            states.add(state["evidence_state"])
            question = record["input"]["questions"]["action"]
            assert set(question) == {"type", "instructions", "criteria"}
            assert question["type"] == "choice"
            assert "stop" in question["criteria"]
            target = record["target"]
            assert set(target) == {"action", "rationale"}
            assert target["rationale"]
            answer_positions.add(list(question["criteria"]).index(target["action"]))
            labels[target["action"]] += 1
        assert labels == inventory["label_counts"]
        assert len(labels) == 6
        assert len(answer_positions) > 1
