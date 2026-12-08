import hashlib
import json
from collections import Counter
from pathlib import Path

from agent_ui.company_network_benchmark import read_split
from agent_ui.company_network_control_benchmark import resolve

ROOT = Path(__file__).parent / "fixtures" / "company_network_control_decisions"


def test_real_control_cases_keep_issuers_and_controller_identifiers_out_of_both_splits():
    manifest = json.loads((ROOT / "manifest.json").read_bytes())
    raw = (ROOT / "sources.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == manifest["sources_sha256"]
    sources = json.loads(raw)
    excluded = {"09740322", "01357507", "00048839", "01026167", "03244928"}
    related = []
    for split, count in (("train", 16), ("test", 10)):
        rows = read_split(ROOT, split)
        assert len(rows) == count == len({row["company_number"] for row in rows})
        assert Counter(row["target"]["action"] for row in rows) == {
            "control_record": count // 2,
            "verify_entity": count // 2,
        }
        numbers = set()
        for row in rows:
            number = row["company_number"]
            numbers.add(number)
            source = sources[number]
            for r in source["control"]["items"]:
                identifier = r.get("identification", {}).get("registration_number", "").upper()
                if identifier:
                    numbers.add(identifier.zfill(8) if identifier.isdigit() else identifier)
            actual = row["target"]["action"]
            alternatives = set(row["input"]["questions"]["action"]["criteria"]) - {actual}
            assert set(row["input"]["state"]) == {"question", "evidence_state", "seconds_remaining"}
            assert alternatives == ({"control_record", "verify_entity", "stop"} - {actual})
            assert resolve(row, actual, source)
            assert all(resolve(row, other, source) is None for other in alternatives)
        assert numbers.isdisjoint(excluded)
        related.append(numbers)
    assert related[0].isdisjoint(related[1])
