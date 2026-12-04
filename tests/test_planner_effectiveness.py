from agent_ui.evidence_gap_planner import Gap, PlannerAudit, PlannerStep, render_planner


def test_closure_uses_gap_identity_not_net_count_and_tracks_partial_progress():
    old = Gap(description="test gap", code="notes", missing_items=["leases", "interest"])
    partial = old.model_copy(update={"missing_items": ["interest"]})
    removed = Gap(description="test gap", code="figure", scope="company", period="2025-12-31")
    added = removed.model_copy(update={"scope": "group"})
    audit = PlannerAudit(
        initial_gaps=[old, removed, removed],
        remaining_gaps=[partial, added],
        seconds=15,
        steps=[
            PlannerStep(
                action="retry_figures",
                reason="test",
                status="progress",
                before=[old, removed],
                after=[partial, added],
                seconds=12,
            )
        ],
    )
    result = audit.effectiveness
    assert result.initial_gaps == result.remaining_gaps == 2
    assert result.changes.closed == result.changes.opened == ["figure"]
    assert result.changes.resolved_items == ["notes: leases"]
    assert result.closure_percent == 50
    assert result.action_seconds == 12 and result.overhead_seconds == 3
    assert not result.actions[0].no_gain


def test_no_gain_failures_and_evidence_only_progress_are_distinct():
    gap = Gap(description="test gap", code="peer")
    steps = [
        PlannerStep(
            action="retry_peer",
            reason="test",
            status=status,
            before=[gap],
            after=[gap],
            detail={"new_evidence": evidence},
            seconds=2,
        )
        for status, evidence in [("no_gain", 0), ("progress", 2), ("failed", 9), ("timed_out", 9)]
    ]
    audit = PlannerAudit(initial_gaps=[gap], remaining_gaps=[gap], steps=steps, seconds=10)
    result = audit.effectiveness
    assert result.no_gain_actions == result.failed_actions == result.timed_out_actions == 1
    assert [a.additional_evidence for a in result.actions] == [0, 2, 0, 0]
    assert result.closure_percent == 0
    text = "\n".join(render_planner(audit.model_dump()))
    assert "1 action(s) with no gain" in text and "10.0s" in text
    assert "timed out" in text and "independent planner-disabled run" in text


def test_reopened_gap_is_not_a_sustained_closure_and_empty_audit_has_no_percentage():
    gap = Gap(description="test gap", code="notes")
    audit = PlannerAudit(
        initial_gaps=[gap],
        remaining_gaps=[gap],
        steps=[
            PlannerStep(
                action="retry_notes", reason="test", status="progress", before=[gap], after=[]
            ),
            PlannerStep(
                action="inspect_filing", reason="test", status="no_gain", before=[], after=[gap]
            ),
        ],
    )
    assert audit.effectiveness.actions[0].changes.closed == ["notes"]
    assert audit.effectiveness.changes.closed == []
    assert PlannerAudit().effectiveness.closure_percent is None
    assert render_planner(PlannerAudit(enabled=False).model_dump()) == []
    legacy = audit.model_dump(exclude={"effectiveness"})
    assert render_planner(legacy) == render_planner(audit.model_dump())
    saved = audit.model_dump()
    saved["effectiveness"] = {"closure_percent": 100}
    restored = PlannerAudit.model_validate(saved)
    assert restored.effectiveness.closure_percent == 0
