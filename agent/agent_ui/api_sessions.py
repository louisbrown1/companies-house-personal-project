"""Shared authentication, browser ownership, and storage for API sessions."""

import asyncio
import os
import secrets

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.engine import make_url

from .state import StateStore

# Optional simple protection for a public service:
# set AGENT_UI_TOKEN, then client must send header X-UI-TOKEN: <token>
AGENT_UI_TOKEN = os.getenv("AGENT_UI_TOKEN")

# Shared durable UI state; agent execution sessions are disposable per attempt.
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./underwriting.db")
if os.getenv("K_SERVICE") and (
    make_url(DATABASE_URL).get_backend_name() != "postgresql" or not AGENT_UI_TOKEN
):
    raise RuntimeError("Cloud Run requires a shared DATABASE_URL and AGENT_UI_TOKEN.")
store = StateStore(DATABASE_URL)


def require_token(request: Request):
    if AGENT_UI_TOKEN and not secrets.compare_digest(
        request.headers.get("X-UI-TOKEN", "").encode(), AGENT_UI_TOKEN.encode()
    ):
        raise HTTPException(status_code=401, detail="Missing/invalid X-UI-TOKEN")


async def session_state(sid, request):
    return await asyncio.to_thread(store.read, sid, request.state.owner)


async def save_state(sid, request, old, **changes):
    payload = {k: v for k, v in (old or {}).items() if k != "version"}
    payload.update(changes)
    return await asyncio.to_thread(
        store.write, sid, request.state.owner, (old or {}).get("version"), payload
    )


async def state_conflict_handler(request, exc):
    return JSONResponse(status_code=409, content={"detail": str(exc)})


async def browser_owner(request: Request, call_next):
    owner = request.cookies.get("uw_owner")
    fresh = not owner or len(owner) != 64
    request.state.owner = secrets.token_hex(32) if fresh else owner
    response = await call_next(request)
    response.set_cookie(
        "uw_owner",
        request.state.owner,
        httponly=True,
        samesite="strict",
        secure=request.url.scheme == "https" or bool(os.getenv("K_SERVICE")),
        max_age=86400,
    )
    return response
