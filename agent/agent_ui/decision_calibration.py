"""Review-gated calibration examples, separate from model training fixtures."""

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, model_validator

from .decision_evaluation import DecisionCase
from .decision_training import TrainingRecord, check_separation


class CalibrationExample(BaseModel):
    model_config = ConfigDict(extra="forbid")
    purpose: Literal["calibration"] = "calibration"
    origin: Literal["authored_scenario"] = "authored_scenario"
    source_family: str
    entities: list[str]
    sector: str
    review_status: Literal["draft", "reviewed"] = "draft"
    reviewer: str = ""
    review_note: str = ""
    reviewed_case_sha256: str = ""
    case: DecisionCase

    @model_validator(mode="after")
    def reviewed_label(self):
        if self.review_status == "reviewed":
            if not self.reviewer.strip() or not self.review_note.strip():
                raise ValueError("Reviewed examples need reviewer and judgement notes")
            if self.reviewed_case_sha256 != case_hash(self.case):
                raise ValueError("Review does not match the current case and label")
        return self


def case_hash(case):
    import hashlib

    return hashlib.sha256(case.model_dump_json().encode()).hexdigest()


def load_calibration(path, *, require_reviewed=True):
    rows = [
        CalibrationExample.model_validate(r)
        for r in json.loads(Path(path).read_text(encoding="utf-8"))
    ]
    if not rows or len({r.case.case_id for r in rows}) != len(rows):
        raise ValueError("Empty calibration set or duplicate case IDs")
    if require_reviewed and any(r.review_status != "reviewed" for r in rows):
        raise ValueError("Draft labels cannot be used to fit calibration thresholds")
    return rows


def audit_separation(rows, development):
    # Treat every previously viewed split as development for this audit.
    prior = [r.model_copy(update={"split": "train"}) for r in development]
    candidates = [
        TrainingRecord(
            split="validation",
            source_family=r.source_family,
            entities=r.entities,
            label_basis="authored_policy_scenario",
            case=r.case,
        )
        for r in rows
    ]
    check_separation(prior + candidates)
