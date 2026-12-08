# app.py
import asyncio
import logging
import os
import traceback
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from pydantic import Field

from .api_requests import SessionRequest
from .api_sessions import (
    browser_owner,
    require_token,
    save_state,
    session_state,
    state_conflict_handler,
)
from .company_router import CompanyRoutes
from .credit_memo_router import create_credit_memo_router
from .model_config import model_provider
from .registry import call_registry_tool
from .report_router import GenerateReportRequest, ReportRoutes
from .state import StateConflict
from .validation import ReportValidationError
from .workflow import generate_report as generate_validated_report
from .workflow import resolve_company

# -----------------------------
# Config
# -----------------------------

# Debug toggles
DEBUG_ERRORS = os.getenv("DEBUG_ERRORS", "0") == "1"

REPORT_TIMEOUT_SEC = int(os.getenv("REPORT_TIMEOUT_SEC", "600"))

logger = logging.getLogger("uvicorn.error")


# -----------------------------
# Request models
# -----------------------------
class ChatRequest(SessionRequest):
    message: str = Field(max_length=4000)


def _flatten_exception_messages(exc: BaseException) -> list[str]:
    """Unwrap Python 3.11 ExceptionGroup / TaskGroup errors into readable causes."""
    msgs: list[str] = []
    if isinstance(exc, BaseExceptionGroup):
        for sub in exc.exceptions:
            msgs.extend(_flatten_exception_messages(sub))
    else:
        msgs.append(f"{type(exc).__name__}: {exc}")
    return msgs


def _is_vertex_429(exc: Exception) -> bool:
    s = " ".join(_flatten_exception_messages(exc))
    return "429" in s and ("RESOURCE_EXHAUSTED" in s or "Resource exhausted" in s)


def _is_timeout_error(exc: Exception) -> bool:
    if isinstance(exc, TimeoutError):
        return True
    s = " ".join(_flatten_exception_messages(exc)).lower()
    timeout_markers = [
        "timeout",
        "timed out",
        "upstream request timeout",
        "readtimeout",
        "connecttimeout",
        "deadlineexceeded",
        "deadline exceeded",
    ]
    return any(m in s for m in timeout_markers)


def _is_transient_retryable(exc: Exception) -> bool:
    return _is_vertex_429(exc) or _is_timeout_error(exc)


def _http_exception_for_agent_error(exc: Exception) -> HTTPException:
    causes = _flatten_exception_messages(exc)
    logger.exception("Agent generation failed")
    if isinstance(exc, ReportValidationError):
        return HTTPException(
            status_code=502,
            detail={
                "code": "invalid_model_report",
                "error": "The model output failed evidence or report-format validation. No report was published.",
                "message": "The model may have returned malformed data or invalid citations. Retrying may not resolve this; the model workflow needs review.",
            },
        )
    detail: Any = {"error": "Report generation failed. Please retry."}
    if DEBUG_ERRORS:
        detail.update(causes=causes, traceback=traceback.format_exc())

    if _is_vertex_429(exc):
        return HTTPException(
            status_code=429,
            detail={
                **detail,
                "message": "Vertex AI capacity/quota temporarily exhausted. Please retry in a moment.",
            },
        )
    if _is_timeout_error(exc):
        return HTTPException(
            status_code=504,
            detail={
                **detail,
                "message": "Upstream timeout while generating the report. Please retry.",
            },
        )
    return HTTPException(status_code=500, detail=detail)


async def resolve_company_via_mcp(query: str) -> dict:
    return await resolve_company(query, call_registry_tool)


async def run_agent_turn(approved: dict, user_text: str) -> str:
    return await generate_validated_report(approved, user_text, call_registry_tool)


async def run_agent_turn_with_retries(approved: dict, user_text: str) -> str:
    async with asyncio.timeout(REPORT_TIMEOUT_SEC):
        # A timed-out local request can still be computing in the model server.
        # Replaying it automatically would duplicate expensive CPU inference.
        delays = [0] if model_provider() == "gemma" else [0, 1, 2]
        for attempt, delay in enumerate(delays):
            if delay:
                await asyncio.sleep(delay)
            try:
                return await run_agent_turn(approved, user_text)
            except Exception as exc:
                if attempt == len(delays) - 1 or not _is_transient_retryable(exc):
                    raise
                logger.warning("Retrying transient report failure, attempt %s", attempt + 1)


# -----------------------------
# FastAPI app
# -----------------------------
app = FastAPI()
app.add_exception_handler(StateConflict, state_conflict_handler)
app.middleware("http")(browser_owner)


@app.get("/", response_class=HTMLResponse)
async def index():
    return Path(__file__).with_name("index.html").read_text(encoding="utf-8")


@app.get("/health")
async def health():
    return {"ok": True}


@app.get("/report-boards.js")
async def report_boards_script():
    return Response(
        Path(__file__).with_name("report-boards.js").read_text(encoding="utf-8"),
        media_type="text/javascript",
    )


@app.get("/report-boards.css")
async def report_boards_styles():
    return Response(
        Path(__file__).with_name("report-boards.css").read_text(encoding="utf-8"),
        media_type="text/css",
    )


@app.get("/favicon.ico")
async def favicon():
    return Response(status_code=204)


@app.post("/api/reset-session")
async def reset_session(req: SessionRequest, request: Request):
    require_token(request)
    old = await session_state(req.session_id, request)
    await save_state(
        req.session_id,
        request,
        old,
        candidates=[],
        approved=None,
        report=None,
        running=None,
        report_error=None,
    )
    return {"session_id": req.session_id, "reset": True}


company_routes = CompanyRoutes(
    require_token=require_token,
    session_state=session_state,
    save_state=save_state,
    resolve_company=lambda query: resolve_company_via_mcp(query),
    agent_error=_http_exception_for_agent_error,
)
app.include_router(company_routes.router)

report_routes = ReportRoutes(
    require_token=require_token,
    session_state=session_state,
    save_state=save_state,
    run_report=lambda approved, prompt: run_agent_turn_with_retries(approved, prompt),
    report_timeout=lambda: REPORT_TIMEOUT_SEC,
    agent_error=_http_exception_for_agent_error,
)
app.include_router(report_routes.router)
app.include_router(create_credit_memo_router(require_token, session_state, save_state))


@app.post("/api/chat")
async def chat(req: ChatRequest, request: Request):
    return await report_routes.generate_report(
        GenerateReportRequest(session_id=req.session_id, message=req.message), request
    )
