"""Provider-independent orchestration: tools own evidence, models select source IDs."""

import asyncio
import os

from pydantic import BaseModel, ConfigDict, Field

from .local_report import generate_local_report
from .registry_context import compact_registry_context
from .report_harness import report_harness
from .research_requests import research_budget, usage_summary


class ApprovedCompany(BaseModel):
    model_config = ConfigDict(extra="forbid")
    company_number: str = Field(pattern=r"^(?:[0-9]{8}|[A-Z]{2}[0-9]{6})$")
    company_name: str | None = None


class CandidateCompany(BaseModel):
    model_config = ConfigDict(extra="allow")
    company_number: str = Field(pattern=r"^(?:[0-9]{8}|[A-Z]{2}[0-9]{6})$")
    title: str = Field(min_length=1)
    score: float = Field(ge=0, le=1)


class CompanyResolution(BaseModel):
    model_config = ConfigDict(extra="allow")
    selected_company_number: str | None = None
    confidence: float = Field(ge=0, le=1)
    rationale: list[str] = Field(default_factory=list)
    candidates: list[CandidateCompany]


async def resolve_company(query, registry_tool):
    result = await registry_tool("resolve_company", {"identifier_or_name": query})
    CompanyResolution.model_validate(result)
    return result


@research_budget
async def generate_report(approved, user_text, registry_tool):
    harness = report_harness.get()
    if harness is not None:
        call_registry = registry_tool

        async def tracked_registry_tool(name, arguments):
            harness.registry_calls[name] += 1
            return await call_registry(name, arguments)

        registry_tool = tracked_registry_tool
    deadline = asyncio.get_running_loop().time() + int(os.getenv("REPORT_TIMEOUT_SEC", "600"))
    company = ApprovedCompany.model_validate(approved)
    pack = await registry_tool(
        "underwriting_pack",
        {"company_number": company.company_number, "include_details": False},
    )
    profile = pack.get("profile", {})
    if (
        pack.get("company_number") != company.company_number
        or profile.get("company_number") != company.company_number
    ):
        raise ValueError("Registry returned a different company")
    if not isinstance(profile.get("company_name"), str) or not profile["company_name"].strip():
        raise ValueError("Registry returned no company name")
    response = await generate_local_report(
        compact_registry_context(pack), user_text, registry_tool, deadline=deadline
    )
    from .credit_memo import report_facts
    from .management_evidence import management_web_rows, registry_rows

    captured = report_facts.get()
    if captured is not None:
        from .registry_relationships import enrich_appointments
        from .registry_relationships import registry_rows as relationship_rows

        relationships = relationship_rows(pack)
        if asyncio.get_running_loop().time() + 40 < deadline:
            relationships = await enrich_appointments(relationships, registry_tool)
        captured.extend(relationships)
        directors = registry_rows(pack)
        captured.extend(directors)
        if asyncio.get_running_loop().time() + 96 < deadline:
            captured.extend(
                await management_web_rows(
                    profile["company_name"],
                    company.company_number,
                    directors,
                    filing_sources=captured,
                )
            )
    if harness is not None:
        harness.research_usage = usage_summary()
    return response
