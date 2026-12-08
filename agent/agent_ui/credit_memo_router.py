"""HTTP routes for the credit memo workspace."""

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field

from .api_requests import SessionRequest
from .credit_memo_inputs import EvidenceReview, FacilityRequest
from .credit_memo_workspace import (
    RegistryIdentityMismatch,
    StaleMemoWorkspace,
    refresh_registry_evidence,
    update_memo_workspace,
    validate_memo_workspace,
)
from .registry import call_registry_tool


class MemoRequest(SessionRequest):
    generated_at: str = Field(max_length=80)
    revision: int = Field(ge=0)
    facility: FacilityRequest
    reviews: dict[str, EvidenceReview] = Field(max_length=500)
    analyst_view: str = Field(default="", max_length=4000)
    generate: bool = False
    refresh_registry: bool = False


def create_credit_memo_router(require_token, session_state, save_state):
    router = APIRouter()

    @router.post("/api/credit-memo")
    async def credit_memo(req: MemoRequest, request: Request):
        require_token(request)
        state = await session_state(req.session_id, request) or {}
        record = state.get("report") or {}
        try:
            workspace = validate_memo_workspace(
                record,
                state.get("approved"),
                req.facility,
                req.reviews,
                generated_at=req.generated_at,
                revision=req.revision,
            )
        except StaleMemoWorkspace as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if req.refresh_registry:
            if req.generate:
                raise HTTPException(
                    422, "Review refreshed registry evidence before generating a memo"
                )
            try:
                updated = await refresh_registry_evidence(
                    {
                        **workspace,
                        **req.model_dump(
                            mode="json", include={"facility", "reviews", "analyst_view"}
                        ),
                    },
                    state["approved"]["company_number"],
                    call_registry_tool,
                )
            except RegistryIdentityMismatch as exc:
                raise HTTPException(422, str(exc)) from exc
        else:
            updated = await update_memo_workspace(
                workspace,
                state["approved"],
                req.facility,
                req.reviews,
                req.analyst_view,
                generate=req.generate,
            )
        await save_state(
            req.session_id, request, state, report={**record, "memo_workspace": updated}
        )
        return updated

    return router
