"""Reviewable strategy proposals. Never imported by the live report workflow."""

import hashlib
import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .business_profiles import Sector


class LessonEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    reference: str = Field(min_length=1, max_length=500)
    observation: str = Field(min_length=1, max_length=1000)


class LessonRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    lesson_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{2,79}$")
    version: int = Field(ge=1)
    function: Literal["note_selection", "document_discovery", "table_extraction", "peer_comparison"]
    sectors: list[Sector] = Field(min_length=1, max_length=6)
    field_ids: list[str] = Field(min_length=1, max_length=12)
    guidance: str = Field(min_length=20, max_length=1200)
    rationale: str = Field(min_length=1, max_length=1500)
    evidence: list[LessonEvidence] = Field(min_length=1, max_length=10)
    regression_tests: list[str] = Field(default_factory=list, max_length=20)
    status: Literal["proposed", "verified", "rejected", "retired"] = "proposed"

    @model_validator(mode="after")
    def check_review(self):
        if self.status == "verified" and not self.regression_tests:
            raise ValueError("Verified lessons require regression-test references")
        for values in (self.sectors, self.field_ids, self.regression_tests):
            if len(set(values)) != len(values) or any(not v.strip() for v in values):
                raise ValueError("Lesson lists must contain unique nonempty values")
        return self

    @property
    def digest(self):
        return hashlib.sha256(json.dumps(self.model_dump(), sort_keys=True).encode()).hexdigest()


def candidate_context(baseline, lessons, sector, field_ids):
    """Create an in-memory advisory overlay; never write or promote a runbook."""
    selected = [
        lesson
        for lesson in lessons
        if lesson.status in {"proposed", "verified"}
        and lesson.function == "note_selection"
        and sector in lesson.sectors
        and set(lesson.field_ids) & set(field_ids)
    ]
    if not selected:
        raise ValueError("No applicable active note-selection lessons")
    if len({lesson.lesson_id for lesson in selected}) != len(selected):
        raise ValueError("Only one version of each lesson may be evaluated")
    addition = "\n\nExperimental retrieval guidance (advisory; source validation is unchanged):\n"
    addition += "\n".join(
        f"[{lesson.lesson_id}@{lesson.version}] {lesson.guidance}" for lesson in selected
    )
    if len(addition) > 3000:
        raise ValueError("Candidate guidance exceeds the 3000-character evaluation budget")
    text = baseline["text"] + addition
    return {
        "text": text,
        "manifest": {
            **baseline["manifest"],
            "experimental_lessons": [
                {"id": lesson.lesson_id, "sha256": lesson.digest} for lesson in selected
            ],
            "sha256": hashlib.sha256(text.encode()).hexdigest(),
        },
    }
