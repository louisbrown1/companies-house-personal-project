"""Request-scoped observations for the live underwriting workflow."""

import os
from collections import Counter
from contextvars import ContextVar
from dataclasses import dataclass, field
from time import monotonic

VEGA_REPORT_ADVICE_SECONDS = 15
VEGA_REPORT_GEMMA_SECONDS = 150


@dataclass
class ReportHarness:
    mode: str
    started: float = field(default_factory=monotonic)
    registry_calls: Counter[str] = field(default_factory=Counter)
    research_usage: dict = field(default_factory=dict)
    planner: dict | None = None
    model_calls: int = 0
    planner_decisions: list[dict] = field(default_factory=list)

    def snapshot(self, evidence_rows):
        return {
            "mode": self.mode,
            "seconds": round(monotonic() - self.started, 3),
            "registry_calls": dict(self.registry_calls),
            "research_usage": self.research_usage,
            "model_calls": self.model_calls,
            "evidence_rows": evidence_rows,
            "planner": self.planner,
        }


report_harness: ContextVar[ReportHarness | None] = ContextVar("report_harness", default=None)


def vega_report_active():
    harness = report_harness.get()
    return harness is not None and harness.mode == "vega"


def bounded_comparison_active():
    harness = report_harness.get()
    return harness is not None and harness.mode in {"vega", "vega_control"}


def new_report_harness():
    mode = os.getenv("REPORT_HARNESS_MODE", "off")
    return ReportHarness(mode) if mode in {"observe", "vega", "vega_control"} else None


def record_planner(planner):
    harness = report_harness.get()
    if harness is not None:
        harness.planner = {
            "enabled": planner.enabled,
            "stop_reason": planner.stop_reason,
            "seconds": planner.seconds,
            "initial_gap_count": len(planner.initial_gaps),
            "remaining_gap_count": len(planner.remaining_gaps),
            "model_decisions": harness.planner_decisions,
            "effectiveness": planner.effectiveness.model_dump(mode="json"),
            "steps": [
                {"action": step.action, "status": step.status, "seconds": step.seconds}
                for step in planner.steps
            ],
            "vega_decisions": [
                decision.model_dump(mode="json") for decision in planner.vega_decisions
            ],
        }
