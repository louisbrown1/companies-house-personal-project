"""HTTP routes and background jobs for underwriting reports."""

import asyncio
import io
import time
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import Field

from .api_requests import SessionRequest
from .credit_memo import report_facts
from .report_harness import new_report_harness, report_harness
from .report_layout import layout_report
from .report_pdf import build_report_pdf_bytes
from .research_requests import progress_sink
from .state import StateConflict


class GenerateReportRequest(SessionRequest):
    message: Optional[str] = Field(default=None, max_length=4000)
    background: bool = False


def _approved_prompt(
    company_number: str, company_name: Optional[str], extra_instruction: Optional[str] = None
) -> str:
    name = company_name or "Approved company"
    prompt = (
        "Generate an underwriting intelligence report for the APPROVED company ONLY.\n"
        f"Approved legal entity: {name}\n"
        f"Companies House number (authoritative): {company_number}\n\n"
        "Treat the company number as authoritative for entity identity.\n"
        "Include:\n"
        "1) Business model summary\n"
        "2) Structured competition view (sector + geography)\n"
        "3) Structured quality view (customer reviews / trade press) with citations and uncertainty if sparse.\n"
    )
    if extra_instruction and extra_instruction.strip():
        prompt += f"\nAdditional user instructions:\n{extra_instruction.strip()}\n"
    return prompt


class ReportRoutes:
    def __init__(
        self, *, require_token, session_state, save_state, run_report, report_timeout, agent_error
    ):
        self.require_token = require_token
        self.session_state = session_state
        self.save_state = save_state
        self.run_report = run_report
        self.report_timeout = report_timeout
        self.agent_error = agent_error
        self.report_tasks: set[asyncio.Task] = set()

        self.router = APIRouter()
        self.router.add_api_route("/api/generate-report", self.generate_report, methods=["POST"])
        self.router.add_api_route("/api/report-status", self.report_status, methods=["GET"])
        self.router.add_api_route("/api/report-pdf", self.report_pdf, methods=["GET"])

    async def generate_report(self, req: GenerateReportRequest, request: Request):
        self.require_token(request)
        old = await self.session_state(req.session_id, request)
        approved = (old or {}).get("approved")
        if not approved:
            raise HTTPException(
                status_code=400,
                detail="No approved company for this session. Resolve and approve a company first.",
            )
        if old.get("running") and old["running"] > time.time():
            raise HTTPException(
                status_code=409, detail="A report is already being generated for this session."
            )
        running = await self.save_state(
            req.session_id,
            request,
            old,
            running=time.time() + self.report_timeout() + 30,
            progress=None,
            report=None,
            report_error=None,
        )
        prompt = _approved_prompt(approved["company_number"], approved["company_name"], req.message)
        if req.background:
            task = asyncio.create_task(
                self._background_report(req.session_id, request, running, approved, prompt)
            )
            self.report_tasks.add(task)
            task.add_done_callback(self.report_tasks.discard)
            return JSONResponse({"status": "running"}, status_code=202)
        return await self._complete_report(req.session_id, request, running, approved, prompt)

    async def _background_report(self, sid, request, running, approved, prompt):
        try:
            await self._complete_report(sid, request, running, approved, prompt)
        except (HTTPException, StateConflict):
            pass  # Failure is persisted; stale jobs cannot overwrite a changed session.

    async def _complete_report(self, sid, request, running, approved, prompt):
        progress_lock = asyncio.Lock()

        async def progress(message):
            nonlocal running
            async with progress_lock:
                running = await self.save_state(sid, request, running, progress=message)

        facts = []
        capture = report_facts.set(facts)
        token = progress_sink.set(progress)
        harness = new_report_harness()
        harness_token = report_harness.set(harness)
        try:
            response = await self.run_report(approved, prompt)
            from .verified_notes import apply_saved_verified_notes, verification_addendum

            workspace = await asyncio.to_thread(
                apply_saved_verified_notes, {"rows": facts, "revision": 0}
            )
            response = verification_addendum(response, workspace)
            record = {
                "session_id": sid,
                "approved_company": approved,
                "response": response,
                "memo_workspace": workspace,
                "generated_at": datetime.now(timezone.utc).isoformat(),
            }
            if harness is not None:
                record["harness"] = harness.snapshot(len(facts))
            await self.save_state(
                sid, request, running, running=None, report=record, report_error=None
            )
            return {**record, "display_text": layout_report(response)}
        except StateConflict:
            raise
        except BaseException as exc:
            try:
                error = (
                    "Report generation reached its time limit while processing sources. No report was published."
                    if isinstance(exc, TimeoutError)
                    else "Report generation stopped before completion. No report was published."
                )
                await self.save_state(sid, request, running, running=None, report_error=error)
            except StateConflict:
                pass
            if not isinstance(exc, Exception):
                raise
            raise self.agent_error(exc)
        finally:
            report_harness.reset(harness_token)
            report_facts.reset(capture)
            progress_sink.reset(token)

    async def report_status(
        self,
        request: Request,
        session_id: str = Query(min_length=16, max_length=128, pattern=r"^[A-Za-z0-9_-]+$"),
    ):
        self.require_token(request)
        state = await self.session_state(session_id, request) or {}
        common = {"approved_company": state.get("approved")}
        if state.get("running"):
            if state["running"] > time.time():
                return {**common, "status": "running", "progress": state.get("progress")}
            return {
                **common,
                "status": "failed",
                "error": "Report generation expired or the server stopped. No report was published.",
            }
        if state.get("report"):
            from .dashboard import hydrate_report_dashboard

            record = hydrate_report_dashboard(state["report"])
            return {
                **common,
                "status": "completed",
                "report": {**record, "display_text": layout_report(record["response"])},
            }
        if state.get("report_error"):
            return {**common, "status": "failed", "error": state["report_error"]}
        return {**common, "status": "idle"}

    async def report_pdf(self, session_id: str, request: Request):
        self.require_token(request)
        record = ((await self.session_state(session_id, request)) or {}).get("report")
        if not record:
            raise HTTPException(
                status_code=404,
                detail="No generated report found for this session. Generate a report first.",
            )
        try:
            pdf_bytes = await asyncio.to_thread(build_report_pdf_bytes, record)
        except Exception as exc:
            raise self.agent_error(exc)
        # ASCII header avoids failures on legal names containing non-Latin characters.
        filename = f"underwriting_report_{record['approved_company']['company_number']}.pdf"
        return StreamingResponse(
            io.BytesIO(pdf_bytes),
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
