"""Typed, dated Companies House relationships, separate from filed financial facts."""

import asyncio
import hashlib
import json
import re
from datetime import date, datetime, timezone
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

API = "https://api.company-information.service.gov.uk"
AREAS = {
    "registry_charge": ("means", "repayment", "insurance"),
    "registry_control": ("character",),
    "registry_appointment": ("character", "ability"),
    "registry_other_appointment": ("character", "ability"),
    "registry_charges_coverage": ("means", "insurance"),
    "registry_control_coverage": ("character",),
    "registry_appointments_coverage": ("character", "ability"),
    "registry_other_appointments_coverage": ("character", "ability"),
}


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid")
    company_number: str = Field(pattern=r"^(?:[0-9]{8}|[A-Z]{2}[0-9]{6})$")
    category: Literal[
        "charge",
        "control",
        "appointment",
        "other_appointment",
        "charges_coverage",
        "control_coverage",
        "appointments_coverage",
        "other_appointments_coverage",
    ]
    source_url: str
    observed_on: date
    name: str = ""
    role: str = ""
    related_company_number: str | None = None
    appointed_on: date | None = None
    ceased_on: date | None = None
    status: str = ""
    controls: list[str] = Field(default_factory=list, max_length=20)
    persons_entitled: list[str] = Field(default_factory=list, max_length=30)
    created_on: date | None = None
    satisfied_on: date | None = None
    fixed_charge: bool | None = None
    floating_charge: bool | None = None
    negative_pledge: bool | None = None
    particulars: str = Field(default="", max_length=2000)
    retrieved: int | None = Field(default=None, ge=0)
    total: int | None = Field(default=None, ge=0)
    complete: bool = False
    collection: Literal["complete", "partial", "unavailable"] = "partial"
    officer_id: str | None = None

    @model_validator(mode="after")
    def source_identity(self):
        u = urlsplit(self.source_url)
        if (
            u.scheme != "https"
            or u.hostname != "api.company-information.service.gov.uk"
            or u.username
            or u.password
            or u.query
            or u.fragment
        ):
            raise ValueError("Unsupported registry source")
        suffix = {
            "charge": "charges/",
            "control": "persons-with-significant-control/",
            "appointment": "appointments/",
            "charges_coverage": "charges",
            "control_coverage": "persons-with-significant-control",
            "appointments_coverage": "officers",
        }
        if self.category in {"other_appointment", "other_appointments_coverage"}:
            if (
                not self.officer_id
                or not re.fullmatch(r"[A-Za-z0-9_-]+", self.officer_id)
                or u.path != f"/officers/{self.officer_id}/appointments"
            ):
                raise ValueError("Appointment must follow an officer source ID")
            if self.category == "other_appointment" and (
                not self.related_company_number
                or not re.fullmatch(r"(?:[0-9]{8}|[A-Z]{2}[0-9]{6})", self.related_company_number)
            ):
                raise ValueError("Missing related company registration")
        else:
            expected = f"/company/{self.company_number}/" + suffix[self.category]
            if self.category.endswith("_coverage"):
                valid = u.path == expected
            else:
                valid = u.path.startswith(expected) and bool(
                    re.fullmatch(r"[A-Za-z0-9_/-]+", u.path[len(expected) :])
                )
            if not valid:
                raise ValueError("Wrong registry company or resource")
        if self.category.endswith("_coverage"):
            expected = (
                self.collection == "complete"
                and self.total is not None
                and self.retrieved == self.total
            )
            if self.complete != expected:
                raise ValueError("Completeness must be supported by collection counts")
        return self


def describe(r):
    dated = f"Companies House snapshot {r.observed_on}: "
    if r.category.endswith("_coverage"):
        label = {
            "charges_coverage": "registered charges",
            "control_coverage": "PSC records",
            "appointments_coverage": "officer appointments",
            "other_appointments_coverage": "appointments for the linked officer ID",
        }[r.category]
        text = f"{r.retrieved if r.retrieved is not None else 'unknown'} {label} retrieved; reported total {r.total if r.total is not None else 'unknown'}; collection {r.collection}."
        if r.complete and r.total == 0 and r.category == "charges_coverage":
            text += " No registered charges returned in the complete collection; this does not establish absence of debt, unregistered security or guarantees."
        return dated + text
    if r.category == "charge":
        flags = "; ".join(
            f"{label}: {value if value is not None else 'not supplied'}"
            for label, value in [
                ("fixed charge", r.fixed_charge),
                ("floating charge", r.floating_charge),
                ("negative pledge", r.negative_pledge),
            ]
        )
        return (
            dated
            + f"Registered charge {r.name}; status {r.status or 'unspecified'}; created {r.created_on or 'unspecified'}; satisfied {r.satisfied_on or 'not recorded'}; persons entitled: {', '.join(r.persons_entitled) or 'not supplied'}; {flags}. Registration does not establish current debt balance, ranking or enforceability."
        )
    if r.category == "control":
        return (
            dated
            + f"PSC {r.name}; registered control: {', '.join(r.controls) or 'not supplied'}; ceased {r.ceased_on or 'not recorded'}. Control is not a guarantee or evidence of available financial support; share bands are not exact percentages."
        )
    target = (
        f"company {r.related_company_number} ({r.name})"
        if r.category == "other_appointment"
        else f"borrower {r.company_number}"
    )
    who = f"Officer source ID {r.officer_id}" if r.category == "other_appointment" else r.name
    return (
        dated
        + f"{who}: {r.role} appointment at {target}; appointed {r.appointed_on or 'not supplied'}; resigned {r.ceased_on or 'not recorded'}. Appointment establishes a registered role, not competence, integrity or a group relationship."
    )


def public_url(record):
    path = urlsplit(record.source_url).path
    if record.category in {"control", "control_coverage"}:
        path = f"/company/{record.company_number}/persons-with-significant-control"
    elif record.category in {"appointment", "appointments_coverage"}:
        path = f"/company/{record.company_number}/officers"
    return "https://find-and-update.company-information.service.gov.uk" + path


def row_for(record):
    data = record.model_dump(mode="json")
    key = [
        record.company_number,
        record.category,
        record.source_url,
        record.related_company_number,
        str(record.appointed_on),
        record.role,
    ]
    return dict(
        id="registry_" + digest(key)[:20],
        kind="registry",
        metric="registry_" + record.category,
        company_number=record.company_number,
        scope="company",
        period=str(record.observed_on),
        page=None,
        url=public_url(record),
        excerpt=describe(record),
        registry_record=data,
        source_response_sha256=digest(data),
    )


def validate_row(row):
    record = Record.model_validate(row["registry_record"])
    expected = row_for(record)
    if any(row.get(k) != v for k, v in expected.items()):
        raise ValueError("Registry evidence differs from its source projection")
    return record


def collection_rows(number, category, response, observed):
    endpoint = {
        "charge": "charges",
        "control": "persons-with-significant-control",
        "appointment": "officers",
    }[category]
    coverage = {
        "charge": "charges_coverage",
        "control": "control_coverage",
        "appointment": "appointments_coverage",
    }[category]
    response = response if isinstance(response, dict) else None
    items = response.get("items", []) if response else []
    if not isinstance(items, list):
        response = {"error": "invalid_items"}
        items = []
    total = (
        response.get("total_count", response.get("total_results"))
        if isinstance(response, dict)
        else None
    )
    if not isinstance(total, int) or isinstance(total, bool) or total < 0:
        total = None
    rows = []
    invalid = 0
    for item in items[:100]:
        try:
            path = item.get("links", {}).get("self", "")
            if not path.startswith(
                f"/company/{number}/{endpoint if category != 'appointment' else 'appointments'}/"
            ):
                raise ValueError("Missing borrower-bound source link")
            data = dict(
                company_number=number,
                category=category,
                source_url=API + path,
                observed_on=observed,
            )
            if category == "charge":
                particulars = item.get("particulars") or {}
                if not isinstance(particulars, dict):
                    particulars = {}
                data.update(
                    name=item.get("charge_code")
                    or item.get("charge_number")
                    or path.rsplit("/", 1)[-1],
                    status=item.get("status", ""),
                    created_on=item.get("created_on"),
                    satisfied_on=item.get("satisfied_on"),
                    persons_entitled=[
                        x["name"] for x in item.get("persons_entitled", []) if x.get("name")
                    ],
                    fixed_charge=particulars.get("contains_fixed_charge"),
                    floating_charge=particulars.get("contains_floating_charge"),
                    negative_pledge=particulars.get("contains_negative_pledge"),
                    particulars=particulars.get("description", "")[:2000],
                )
                data["name"] = str(data["name"])
            elif category == "control":
                data.update(
                    name=item["name"],
                    controls=item.get("natures_of_control", []),
                    ceased_on=item.get("ceased_on"),
                )
            else:
                link = item.get("links", {}).get("officer", {}).get("appointments", "")
                match = re.fullmatch(r"/officers/([A-Za-z0-9_-]+)/appointments", link)
                data.update(
                    name=item["name"],
                    role=item["officer_role"],
                    appointed_on=item.get("appointed_on"),
                    ceased_on=item.get("resigned_on"),
                    officer_id=match[1] if match else None,
                )
            rows.append(row_for(Record(**data)))
        except (ValueError, KeyError, TypeError):
            invalid += 1
    complete = (
        isinstance(response, dict)
        and not response.get("error")
        and total is not None
        and len(items) == total
        and len(items) <= 100
        and response.get("start_index", 0) == 0
        and not invalid
    )
    state = (
        "complete"
        if complete
        else "unavailable"
        if response is None or response.get("error")
        else "partial"
    )
    rows.append(
        row_for(
            Record(
                company_number=number,
                category=coverage,
                source_url=f"{API}/company/{number}/{endpoint}",
                observed_on=observed,
                retrieved=len(rows),
                total=total,
                complete=complete,
                collection=state,
            )
        )
    )
    return rows


def registry_rows(pack, observed=None):
    number = pack["company_number"]
    if pack.get("profile", {}).get("company_number") != number:
        raise ValueError("Registry identity mismatch")
    observed = observed or datetime.now(timezone.utc).date()
    return [
        r
        for kind, key in [("charge", "charges"), ("control", "psc"), ("appointment", "officers")]
        for r in collection_rows(number, kind, pack.get(key), observed)
    ]


async def enrich_appointments(rows, registry):
    """Follow at most three active director source IDs; never search by personal name."""
    result = list(rows)
    selected = []
    seen = set()
    for row in rows:
        r = validate_row(row)
        if (
            r.category == "appointment"
            and "director" in r.role
            and not r.ceased_on
            and r.officer_id
            and r.officer_id not in seen
        ):
            seen.add(r.officer_id)
            selected.append(r)
    for r in selected[:3]:
        total = None
        retrieved = 0
        complete = False
        state = "unavailable"
        try:
            async with asyncio.timeout(12):
                data = await registry(
                    "officer_appointments", {"officer_id": r.officer_id, "items_per_page": 20}
                )
            items = data.get("items", [])
            total = data.get("total_results")
            if not isinstance(total, int) or isinstance(total, bool) or total < 0:
                total = None
            retrieved = min(len(items), 20)
            complete = (
                total is not None
                and len(items) == total
                and len(items) <= 20
                and data.get("start_index", 0) == 0
            )
            state = "complete" if complete else "partial"
            for item in items[:20]:
                company = item.get("appointed_to") or {}
                if company.get("company_number") == r.company_number:
                    continue
                other = Record(
                    company_number=r.company_number,
                    category="other_appointment",
                    source_url=f"{API}/officers/{r.officer_id}/appointments",
                    observed_on=r.observed_on,
                    officer_id=r.officer_id,
                    name=company.get("company_name", ""),
                    related_company_number=company.get("company_number"),
                    role=item.get("officer_role", ""),
                    appointed_on=item.get("appointed_on"),
                    ceased_on=item.get("resigned_on"),
                )
                result.append(row_for(other))
        except Exception:
            complete = False
            state = "unavailable"
        result.append(
            row_for(
                Record(
                    company_number=r.company_number,
                    category="other_appointments_coverage",
                    source_url=f"{API}/officers/{r.officer_id}/appointments",
                    observed_on=r.observed_on,
                    officer_id=r.officer_id,
                    retrieved=retrieved,
                    total=total,
                    complete=complete,
                    collection=state,
                )
            )
        )
    return list({r["id"]: r for r in result}.values())


def reviewed_registry(rows, reviews):
    accepted = []
    for row in rows:
        review = reviews.get(row["id"])
        if not row.get("registry_record") or not review or review.status != "confirmed":
            continue
        try:
            record = validate_row(row)
        except (ValueError, KeyError, TypeError):
            continue
        accepted.append((row, record))
    return accepted


class RegistryCheck(BaseModel):
    company_number: str | None = None
    question: str
    status: Literal["evidenced", "partial", "unchecked"]
    finding: str
    evidence_ids: list[str]
    areas: list[str]


def checks(rows, reviews):
    accepted = reviewed_registry(rows, reviews)
    result = []
    for category, label, areas in [
        ("charges_coverage", "What registered charges are returned?", ["means", "insurance"]),
        ("control_coverage", "Who is registered as controlling the borrower?", ["character"]),
        (
            "appointments_coverage",
            "Which borrower officer appointments are registered?",
            ["character", "ability"],
        ),
    ]:
        coverage = [(r, v) for r, v in accepted if v.category == category]
        if not coverage:
            result.append(
                RegistryCheck(
                    question=label,
                    status="unchecked",
                    finding="No confirmed registry collection evidence.",
                    evidence_ids=[],
                    areas=areas,
                )
            )
            continue
        row, record = max(coverage, key=lambda pair: pair[1].observed_on)
        kind = {
            "charges_coverage": "charge",
            "control_coverage": "control",
            "appointments_coverage": "appointment",
        }[category]
        records = [
            (r, v)
            for r, v in accepted
            if v.category == kind
            and v.observed_on == record.observed_on
            and v.company_number == record.company_number
        ]
        complete = record.complete and len(records) == record.total
        finding = describe(record)
        if kind == "control":
            finding += (
                " Registered PSCs: "
                + (
                    "; ".join(
                        v.name + " (" + ", ".join(v.controls) + ")"
                        for _, v in records
                        if not v.ceased_on
                    )
                    or "none in reviewed records"
                )
                + ". Ownership does not establish a support undertaking."
            )
        if kind == "appointment":
            finding += f" {sum('director' in v.role and not v.ceased_on for _, v in records)} director records have no resignation recorded. Management competence and conduct remain unassessed."
        result.append(
            RegistryCheck(
                company_number=record.company_number,
                question=label,
                status="evidenced" if complete else "partial",
                finding=finding,
                evidence_ids=[row["id"]] + [r["id"] for r, _ in records],
                areas=areas,
            )
        )
    return result


def merge_workspace(workspace, recovered):
    """Replace the dated registry snapshot; changed facts never inherit approval."""
    from copy import deepcopy

    updated = deepcopy(workspace)
    prior = {r["id"]: r for r in workspace["rows"]}
    for row in recovered:
        validate_row(row)
        if row["id"] in prior and not prior[row["id"]].get("registry_record"):
            raise ValueError("Registry evidence ID collision")
    if len({r["id"] for r in recovered}) != len(recovered):
        raise ValueError("Duplicate registry evidence IDs")
    rows = [r for r in updated["rows"] if not r.get("registry_record")] + recovered
    reviews = updated.setdefault("reviews", {})
    for eid in list(reviews):
        new = next((r for r in rows if r["id"] == eid), None)
        if new is None or new != prior.get(eid):
            reviews.pop(eid)
    updated.update(rows=rows, revision=workspace["revision"] + 1, draft=None)
    for review in updated.get("facility", {}).get("campari_reviews", {}).values():
        review["reviewed"] = False
    return updated
