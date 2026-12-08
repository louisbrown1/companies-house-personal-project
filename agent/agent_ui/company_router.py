"""HTTP routes for company resolution and approval."""

from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field

from .api_requests import SessionRequest


class ResolveCompanyRequest(SessionRequest):
    query: str = Field(min_length=1, max_length=200)


class ApproveCompanyRequest(SessionRequest):
    company_number: str = Field(pattern=r"^(?:[0-9]{8}|[A-Z]{2}[0-9]{6})$")
    company_name: Optional[str] = Field(default=None, max_length=300)


class CompanyRoutes:
    def __init__(self, *, require_token, session_state, save_state, resolve_company, agent_error):
        self.require_token = require_token
        self.session_state = session_state
        self.save_state = save_state
        self.resolve_company = resolve_company
        self.agent_error = agent_error

        self.router = APIRouter()
        self.router.add_api_route(
            "/api/resolve-company", self.resolve_company_endpoint, methods=["POST"]
        )
        self.router.add_api_route(
            "/api/approve-company", self.approve_company_endpoint, methods=["POST"]
        )

    async def resolve_company_endpoint(self, req: ResolveCompanyRequest, request: Request):
        self.require_token(request)
        old = await self.session_state(req.session_id, request)
        searching = await self.save_state(
            req.session_id,
            request,
            old,
            candidates=[],
            approved=None,
            report=None,
            running=None,
            report_error=None,
        )
        try:
            result = await self.resolve_company(req.query)
        except Exception as exc:
            raise self.agent_error(exc)
        candidates = result.get("candidates", [])
        if not isinstance(candidates, list) or any(
            not isinstance(c, dict) or not c.get("company_number") or not c.get("title")
            for c in candidates
        ):
            raise HTTPException(status_code=502, detail="Registry returned invalid candidates")
        await self.save_state(req.session_id, request, searching, candidates=candidates)
        return {"session_id": req.session_id, "resolution": result}

    async def approve_company_endpoint(self, req: ApproveCompanyRequest, request: Request):
        self.require_token(request)
        old = await self.session_state(req.session_id, request)
        match = next(
            (
                c
                for c in (old or {}).get("candidates", [])
                if c.get("company_number") == req.company_number
            ),
            None,
        )
        if match is None:
            raise HTTPException(
                status_code=400, detail="Resolve a company first and select a current candidate."
            )
        approved = {"company_number": match["company_number"], "company_name": match["title"]}
        await self.save_state(
            req.session_id,
            request,
            old,
            approved=approved,
            report=None,
            running=None,
            report_error=None,
        )
        return {"session_id": req.session_id, "approved_company": approved}
