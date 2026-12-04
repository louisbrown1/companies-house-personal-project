"""Measure observed planner changes without treating prose or net counts as evidence."""

from pydantic import BaseModel, Field


class GapChange(BaseModel):
    closed: list[str] = Field(default_factory=list)
    opened: list[str] = Field(default_factory=list)
    resolved_items: list[str] = Field(default_factory=list)


class ActionEffectiveness(BaseModel):
    action: str
    status: str
    seconds: float
    changes: GapChange
    additional_evidence: int = 0
    no_gain: bool = False


class PlannerEffectiveness(BaseModel):
    initial_gaps: int
    remaining_gaps: int
    changes: GapChange
    closure_percent: float | None = None
    seconds: float
    action_seconds: float
    overhead_seconds: float
    no_gain_actions: int
    failed_actions: int
    timed_out_actions: int
    actions: list[ActionEffectiveness]


def gap_key(gap):
    return (gap.code, gap.company_number, gap.scope, gap.period, gap.metric)


def changes(before, after):
    old = {gap_key(g): g for g in before}
    new = {gap_key(g): g for g in after}
    return GapChange(
        closed=sorted(old[k].code for k in old.keys() - new.keys()),
        opened=sorted(new[k].code for k in new.keys() - old.keys()),
        resolved_items=sorted(
            f"{old[k].code}: {item}"
            for k in old.keys() & new.keys()
            for item in set(old[k].missing_items) - set(new[k].missing_items)
        ),
    )


def measure(audit):
    actions = []
    for step in audit.steps:
        completed = step.status in {"progress", "no_gain"}
        delta = changes(step.before, step.after) if completed else GapChange()
        raw = step.detail.get("new_evidence", 0)
        evidence = raw if completed and type(raw) is int and raw >= 0 else 0
        actions.append(
            ActionEffectiveness(
                action=step.action,
                status=step.status,
                seconds=step.seconds,
                changes=delta,
                additional_evidence=evidence,
                no_gain=completed and not (delta.closed or delta.resolved_items or evidence),
            )
        )
    delta = changes(audit.initial_gaps, audit.remaining_gaps)
    initial = len({gap_key(g) for g in audit.initial_gaps})
    action_seconds = round(sum(s.seconds for s in audit.steps), 2)
    return PlannerEffectiveness(
        initial_gaps=initial,
        remaining_gaps=len({gap_key(g) for g in audit.remaining_gaps}),
        changes=delta,
        closure_percent=round(100 * len(delta.closed) / initial, 1) if initial else None,
        seconds=audit.seconds,
        action_seconds=action_seconds,
        overhead_seconds=round(max(0, audit.seconds - action_seconds), 2),
        no_gain_actions=sum(a.no_gain for a in actions),
        failed_actions=sum(a.status == "failed" for a in actions),
        timed_out_actions=sum(a.status == "timed_out" for a in actions),
        actions=actions,
    )
