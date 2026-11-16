"""Typed, auditable web discovery; quoted pages support model interpretations."""

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl


class DiscoveryModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Quote(DiscoveryModel):
    source_id: str
    quote: str = Field(min_length=12, max_length=700)


class BusinessFacet(Quote):
    code: Literal[
        "current_accounts",
        "savings",
        "mortgages",
        "residential_mortgages",
        "buy_to_let",
        "business_lending",
        "consumer_credit",
        "asset_finance",
        "corporate_banking",
        "retail_goods",
        "wholesale_goods",
        "manufacturing",
        "professional_services",
        "software",
        "individuals",
        "landlords",
        "smes",
        "corporates",
        "uk",
        "international",
    ]


class ProfileDraft(DiscoveryModel):
    facets: list[BusinessFacet] = Field(max_length=10)
    uncertainties: list[str] = Field(default_factory=list, max_length=5)


class ProfileSelection(DiscoveryModel):
    selected_ids: list[str] = Field(
        max_length=10,
        description="IDs of supported business-profile statements; choose products, customers and operating geography where evidenced.",
    )


class PageSource(DiscoveryModel):
    source_id: str
    url: HttpUrl
    text: str = Field(max_length=6000)
    kind: Literal["search_snippet", "page_content"]
    retrieved_at: str


class AssetContext(DiscoveryModel):
    amount_gbp: Decimal = Field(gt=0)
    period: date
    source_url: HttpUrl
    page: int = Field(ge=1)
    excerpt: str = Field(min_length=1)


class BusinessProfile(ProfileDraft):
    company_name: str
    company_number: str
    identity_quotes: list[Quote]
    sources: list[PageSource]
    assets: AssetContext | None = None


class CandidateProposal(Quote):
    name: str = Field(
        min_length=3,
        max_length=120,
        description="Copy a candidate business/brand name appearing in the cited source; do not invent a legal suffix.",
    )


class FilingCitation(DiscoveryModel):
    text: str
    url: HttpUrl


class CriterionEvidence(DiscoveryModel):
    criterion: Literal["product", "customer segment", "operating geography"]
    status: Literal["supported", "unestablished", "unavailable"]
    explanation: str
    subject: FilingCitation | None = None
    candidate: FilingCitation | None = None


class CandidateDecision(DiscoveryModel):
    criteria: list[CriterionEvidence] = Field(default_factory=list)
    name: str
    company_number: str | None = None
    status: Literal["lead", "shortlisted", "excluded", "included"]
    reasons: list[str]
    discovery_evidence: Quote | None = None
    profile: BusinessProfile | None = None
    shared_facets: list[str] = Field(default_factory=list)


PeerAction = Literal["switch_directory", "competitor_search", "sector_search"]


class ResearchStep(DiscoveryModel):
    action: PeerAction
    reason: str = Field(min_length=1, max_length=300)
    expected_evidence: str = Field(min_length=1, max_length=300)
    outcome: str = ""


class PeerResearchState(DiscoveryModel):
    company_number: str
    issuer_sources: list[str]
    verified_facets: list[str]
    missing_evidence: str = "An independent candidate with verified business overlap"
    seconds_remaining: int = Field(ge=0)
    available_actions: list[PeerAction]
    first_lead_source: str | None = None
    candidate_outcomes: list[str] = Field(default_factory=list)
    steps: list[ResearchStep] = Field(default_factory=list)


class DiscoveryAudit(DiscoveryModel):
    filing_discovery: bool = False
    research: PeerResearchState | None = None
    status: Literal["completed", "partial", "unavailable"] = "unavailable"
    subject: BusinessProfile | None = None
    candidates: list[CandidateDecision] = Field(default_factory=list)
    discovery_sources: list[PageSource] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    searches: list[str] = Field(default_factory=list)
