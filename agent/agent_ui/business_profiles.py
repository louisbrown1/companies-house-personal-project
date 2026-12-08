"""Conservative company-activity profiles anchored to verified filing quotations."""

import re
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Sector = Literal[
    "bank", "retail", "trading", "insurance_carrier", "insurance_broker", "insurance_service"
]
InsuranceProfile = Literal["insurance_carrier", "insurance_broker", "insurance_service"]
INSURANCE_PROFILES = ("insurance_carrier", "insurance_broker", "insurance_service")


class ProfileEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    profile: InsuranceProfile
    page: int = Field(ge=1)
    quotation: str = Field(min_length=10, max_length=1000)
    scope: Literal["company"] = "company"


class BusinessProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    profile: InsuranceProfile | None = None
    status: Literal["supported", "unresolved", "conflicting"] = "unresolved"
    company_number: str = ""
    period: str = ""
    pdf_sha256: str = ""
    evidence: list[ProfileEvidence] = Field(default_factory=list)

    @model_validator(mode="after")
    def consistent_evidence(self):
        kinds = {e.profile for e in self.evidence}
        if self.status == "supported" and (not self.profile or kinds != {self.profile}):
            raise ValueError("Supported profile requires matching source evidence")
        if self.status == "supported":
            if not re.fullmatch(
                r"(?:[0-9]{8}|[A-Z]{2}[0-9]{6})", self.company_number
            ) or not re.fullmatch(r"[a-f0-9]{64}", self.pdf_sha256):
                raise ValueError("Supported profile requires company and PDF identity")
            date.fromisoformat(self.period)
        if self.status != "supported" and self.profile is not None:
            raise ValueError("Unresolved/conflicting activity cannot select a profile")
        if self.status == "conflicting" and len(kinds) < 2:
            raise ValueError("Conflicting profiles require conflicting evidence")
        return self


def classify_document(document):
    """Neither a brand name, SIC code, group activity nor a policy template is proof."""
    from .figure_extraction import rows_from_boxes
    from .ocr_fallback import canonical

    identity = document.get("identity", {})
    result = dict(
        company_number=identity.get("company_number", ""),
        period=identity.get("period", ""),
        pdf_sha256=document.get("sha256", ""),
    )
    if not identity.get("verified"):
        return BusinessProfile(**result)
    evidence = []
    for page in document.get("pages", []):
        # Do not drop low-confidence words: doing so could erase a negation.
        text = ""
        uncertain = []
        for row in rows_from_boxes(page["boxes"]):
            for cell in row["cells"]:
                start = len(text)
                text += cell["text"] + " "
                fallback = cell.get("fallback", {})
                corroborated = (
                    fallback.get("verified") is True
                    and fallback.get("method") == "cross-engine-source-agreement"
                    and sum(
                        canonical(t) == canonical(cell["text"])
                        for t in fallback.get("readings", [])
                    )
                    >= 2
                )
                if cell.get("score", 0) < 0.94 and not corroborated:
                    uncertain.append((start, len(text)))
        for match in re.finditer(r"\bthe company\b[^.!?]{10,750}(?:[.!?]|$)", text, re.I):
            if any(start < match.end() and end > match.start() for start, end in uncertain):
                continue
            quote = match.group().strip()
            value = quote.lower()
            if re.search(
                r"\b(?:not|never|formerly|previously|ceased|subsidiar(?:y|ies)|parent)\b", value
            ):
                continue
            if not re.search(
                r"principal(?: and ongoing)? activit|\bis (?:an? )?|\bacts as|\boperates as|^the company underwrites (?:insurance|reinsurance) risk",
                value,
            ):
                continue
            profile = None
            if re.match(
                r"the company underwrites (?:insurance|reinsurance) risk\b", value
            ) and not re.search(r"on behalf of|as (?:an? )?agent", value):
                profile = "insurance_carrier"
            elif (
                re.search(
                    r"employing entity|expense processing|administrative services|support services",
                    value,
                )
                and re.search(r"insurance|reinsurance|underwriting", value)
                and re.search(r"group|affiliat|segments?", value)
            ):
                profile = "insurance_service"
            elif re.search(
                r"(?:is|acts as|operates as) (?:an? )?insurance (?:broker|intermediar)|principal(?: and ongoing)? activit.{0,90}insurance (?:broking|brokerage|distribution)",
                value,
            ):
                profile = "insurance_broker"
            elif re.search(
                r"(?:is|acts as|operates as) (?:an? )?(?:authorised |regulated )?(?:insurer|reinsurer)\b|principal(?: and ongoing)? activit.{0,90}(?:underwriting|writing|carrying on) (?:general |life |non.life )?(?:insurance|reinsurance)|principal(?: and ongoing)? activit.{0,90}(?:insurance|reinsurance) underwriting",
                value,
            ):
                if not re.search(r"services|broker|agent|on behalf of", value):
                    profile = "insurance_carrier"
            if profile:
                evidence.append(
                    ProfileEvidence(profile=profile, page=page["page"], quotation=quote)
                )
    profiles = {e.profile for e in evidence}
    retained = [
        e
        for profile in sorted(profiles)
        for e in [item for item in evidence if item.profile == profile][:4]
    ]
    return BusinessProfile(
        **result,
        profile=next(iter(profiles)) if len(profiles) == 1 else None,
        status="supported" if len(profiles) == 1 else "conflicting" if profiles else "unresolved",
        evidence=retained,
    )


async def classify_with_ocr(path, document, sector=None):
    """Retry at most two observed business-description pages, never infer a profile."""
    import asyncio

    from .document_context import bind_document
    from .filing_reader import refine_note_pages

    profile = classify_document(document)
    audit = {"pages": [], "status": "not_needed"}
    identity = document.get("identity", {})
    if (
        profile.status != "unresolved"
        or not identity.get("verified")
        or (
            sector not in INSURANCE_PROFILES
            and not re.search(r"insur|reinsur", identity.get("company_name", ""), re.I)
        )
    ):
        return document, profile, audit
    candidates = sorted(
        {
            p["page"]
            for p in document["pages"]
            if p["page"] <= 12
            and not any(
                re.fullmatch(r"(?:table of )?contents", b["text"].strip(), re.I) for b in p["boxes"]
            )
            and any(
                len(b["text"]) <= 100
                and re.search(
                    r"strategic report|review of (?:the )?business|principal activit|business (?:overview|model)",
                    b["text"],
                    re.I,
                )
                for b in p["boxes"]
            )
        }
    )[:2]
    audit["status"] = "unresolved"
    for page in candidates:
        audit["pages"].append(page)
        try:
            refined = await asyncio.to_thread(refine_note_pages, path, document, [page])
            document = bind_document(
                refined, identity["company_name"], identity["company_number"], identity["period"]
            )
        except Exception as exc:
            audit["error"] = type(exc).__name__
            break
        profile = classify_document(document)
        if not document["identity"]["verified"]:
            audit["status"] = "identity_conflict"
            break
        audit["status"] = profile.status
        if profile.status != "unresolved":
            break
    return document, profile, audit


async def apply_filing_profile(path, document, filing, company_type):
    """Record the activity-page OCR audit and update the verified filing's company type."""
    document, profile, retry = await classify_with_ocr(path, document, company_type)
    filing["business_profile_retry"] = retry
    filing["document_identity"] = document["identity"]
    if not filing["document_identity"]["verified"]:
        return document, company_type

    filing["business_profile"] = profile.model_dump(mode="json")
    if profile.status == "supported":
        filing["banking"] = False
        company_type = profile.profile
    elif company_type in INSURANCE_PROFILES:
        company_type = "trading"
    return document, company_type


def filing_issuer_website_candidates(document, company_name):
    """Find issuer website candidates in the filing's cached source pages."""
    from .browser_research import document_issuer_links
    from .document_navigation import cached_pages

    return document_issuer_links(
        {**document, "pages": list(cached_pages(document).values())}, company_name
    )
