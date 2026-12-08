"""Bounded loopback-only advice; Gemma retains the planner decision."""

import asyncio
import os
from contextvars import ContextVar
from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict

from .decision_evaluation import Action
from .report_harness import VEGA_REPORT_ADVICE_SECONDS, report_harness, vega_report_active


class VegaAdvice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["ok", "unavailable", "invalid", "disabled"]
    action: Action | None = None
    policy: str | None = None
    calibrated: Literal[False] = False
    error: str | None = None
    gemma_action: Action | None = None


class AdvisorDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    advice: VegaAdvice
    gemma_action: Action | None = None
    advice_seconds: float = 0
    decision_seconds: float = 0
    step_index: int | None = None
    error: str | None = None


advice_context: ContextVar[VegaAdvice | None] = ContextVar("vega_advice", default=None)


def evidence_state(gaps, previous):
    """Keep the trained prose-state interface without dropping scope or outcomes."""
    lines = []
    for gap in gaps:
        lines.append(gap.description)
        context = {
            name: getattr(gap, name)
            for name in (
                "company_number",
                "scope",
                "period",
                "metric",
                "missing_items",
                "source_pages",
            )
            if getattr(gap, name)
        }
        if context:
            lines.append("Target: " + "; ".join(f"{key}={value}" for key, value in context.items()))
    for step in previous:
        lines.append(
            f"Previous {step.action}: {step.status}; remaining gaps: "
            + ", ".join(g.code for g in step.after)
        )
        if step.detail.get("reason"):
            lines.append(str(step.detail["reason"]))
    return "\n".join(lines)


async def get_advice(actions, gaps, remaining, previous):
    harness = report_harness.get()
    if harness is not None and harness.mode == "vega_control":
        return VegaAdvice(status="disabled")
    live_harness = vega_report_active()
    if os.getenv("VEGA_PLANNER_MODE", "off") != "advisor" and not live_harness:
        return VegaAdvice(status="disabled")
    url = os.getenv("VEGA_ADVISOR_URL", "http://127.0.0.1:9380").rstrip("/")
    parsed = urlsplit(url)
    if (
        parsed.scheme != "http"
        or parsed.hostname not in {"127.0.0.1", "::1", "localhost"}
        or parsed.username
        or parsed.password
    ):
        return VegaAdvice(status="invalid", error="Non-local advisor URL")
    if not actions or remaining < 30:
        return VegaAdvice(status="disabled")
    state = evidence_state(gaps, previous)
    timeout = VEGA_REPORT_ADVICE_SECONDS if live_harness else 3
    try:
        async with asyncio.timeout(timeout):
            async with httpx.AsyncClient(
                timeout=timeout - 0.2, trust_env=False, follow_redirects=False
            ) as client:
                response = await client.post(
                    url + "/decision",
                    json={"state": state, "actions": actions, "remaining": remaining},
                )
                response.raise_for_status()
                if len(response.content) > 8192:
                    raise ValueError("Oversized advisor response")
                result = VegaAdvice.model_validate(response.json())
        if (
            result.status != "ok"
            or result.action not in [*actions, "stop"]
            or not result.policy
            or result.gemma_action is not None
        ):
            raise ValueError("Invalid advisor decision")
        return result
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        return VegaAdvice(status="unavailable", error=type(exc).__name__)
