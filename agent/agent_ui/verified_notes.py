"""Carry visually reviewed note corrections across reports of the identical filing."""

import hashlib
import json
from copy import deepcopy
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl

ROOT = Path(__file__).resolve().parents[2]
REGISTER = ROOT / ".data" / "verified_notes.json"


class VerifiedNote(BaseModel):
    model_config = ConfigDict(extra="forbid")
    document_url: HttpUrl
    pdf_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    pdf_cache_name: str = Field(pattern=r"^[a-f0-9]{64}\.pdf$")
    page: int = Field(ge=1)
    period: date
    kind: Literal["note", "management"]
    metric: str = Field(min_length=1)
    original_excerpt: str | None
    original_scope: str | None
    excerpt: str = Field(min_length=10)
    scope: Literal["company", "group", "scope unconfirmed"]
    scope_basis: str = Field(min_length=10)
    interpretation: str = Field(min_length=10, max_length=500)
    reviewed_on: date


def carry_verified_notes(workspace, records, document_hashes):
    updated = deepcopy(workspace)
    applied = []
    skipped = []
    for record in records:
        note = VerifiedNote.model_validate(record)
        url = str(note.document_url)
        if document_hashes.get(url) != note.pdf_sha256:
            skipped.append("PDF hash unavailable or changed")
            continue
        filing_rows = [
            r
            for r in updated["rows"]
            if r.get("url", "").partition("#")[0] == url and r.get("period") == str(note.period)
        ]
        if not filing_rows:
            skipped.append("Filing or period absent")
            continue
        key = hashlib.sha256(note.model_dump_json().encode()).hexdigest()
        # Never use positional evidence IDs as cross-report identity.
        if any(r.get("source_verification", {}).get("record_digest") == key for r in filing_rows):
            continue
        candidates = [
            r
            for r in filing_rows
            if r.get("page") == note.page
            and r.get("kind") == note.kind
            and r.get("metric") == note.metric
            and r.get("excerpt") == note.original_excerpt
            and r.get("scope") == note.original_scope
        ]
        if note.original_excerpt is None:
            row = dict(
                id="verified_note_" + key[:16],
                kind=note.kind,
                metric=note.metric,
                url=url + f"#page={note.page}",
                page=note.page,
                period=str(note.period),
            )
        elif len(candidates) == 1:
            row = candidates[0]
            review = updated.get("reviews", {}).get(row["id"], {})
            if review.get("status") in {"excluded", "corrected"} or review.get("reason"):
                skipped.append("Existing explicit review preserved")
                continue
        else:
            skipped.append("Original evidence changed or ambiguous")
            continue
        before = deepcopy(row)
        row.update(
            excerpt=note.excerpt,
            scope=note.scope,
            source_pdf_sha256=note.pdf_sha256,
            scope_evidence={"basis": "visual_page_review", "quotation": note.scope_basis},
            attribution="Visually verified filing transcription; source interpretation remains distinct from facility approval",
            source_verification={
                "method": "visual_pdf_review",
                "sha256": note.pdf_sha256,
                "page": note.page,
                "reviewed_on": str(note.reviewed_on),
                "record_digest": key,
            },
        )
        if note.original_excerpt is None:
            updated["rows"].append(row)
        updated.setdefault("reviews", {})[row["id"]] = {
            "status": "confirmed",
            "reason": note.interpretation,
        }
        applied.append(
            {"before": before, "after": deepcopy(row), "interpretation": note.interpretation}
        )
    if applied:
        updated["revision"] = updated.get("revision", 0) + 1
        updated["draft"] = None
        for review in updated.get("facility", {}).get("campari_reviews", {}).values():
            review["reviewed"] = False
    if applied or skipped:
        updated["verification_carry_forward"] = {"applied": applied, "skipped": skipped}
    return updated


def apply_saved_verified_notes(workspace):
    if not REGISTER.exists():
        return workspace
    records = [
        VerifiedNote.model_validate(r) for r in json.loads(REGISTER.read_text(encoding="utf-8"))
    ]
    hashes = {}
    for note in records:
        path = ROOT / ".data/accounts" / note.pdf_cache_name
        url = str(note.document_url)
        current = {
            r.get("source_pdf_sha256")
            for r in workspace["rows"]
            if r.get("url", "").partition("#")[0] == url
        }
        if current == {note.pdf_sha256} and path.exists() and url not in hashes:
            hashes[url] = hashlib.sha256(path.read_bytes()).hexdigest()
    return carry_verified_notes(workspace, records, hashes)


def verification_addendum(response, workspace):
    applied = workspace.get("verification_carry_forward", {}).get("applied", [])
    if not applied:
        return response
    lines = [
        "",
        "",
        "## Verified accounts review",
        "The following source-checked notes supersede the corresponding OCR excerpts and scope labels above. They do not establish current forecast affordability.",
    ]
    for item in applied:
        row = item["after"]
        original = item["before"].get("excerpt")
        if original and original != row["excerpt"]:
            response = response.replace(original, row["excerpt"])
        lines.append(f"- {item['interpretation']} [{row['id']}, page {row['page']}]({row['url']})")
    return response + "\n".join(lines)
