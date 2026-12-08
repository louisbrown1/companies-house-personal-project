import asyncio
from copy import deepcopy

import pytest
from pydantic import ValidationError

from agent_ui import evidence_gap_planner as planner
from agent_ui import gap_actions
from agent_ui.peer_models import PeerReport


@pytest.fixture
def state(monkeypatch):
    monkeypatch.setenv("EVIDENCE_GAP_PLANNER_ENABLED", "1")
    accounts = {
        "filings": [
            {
                "period": "2025-12-31",
                "banking": True,
                "document_identity": {"verified": True},
                "figures": {"customer_loans": {"value": "100", "scope": "company"}},
                "page_selection": {"missing_validated_fields": ["cet1"]},
                "banking_notes": {"metrics": []},
            }
        ],
        "gaps": [],
    }
    return accounts, PeerReport(sector="bank", runbook_sha256="test")


def limits(**changes):
    return planner.PlannerLimits(
        total_seconds=1,
        action_seconds=0.05,
        decision_seconds=0.05,
        minimum_action_seconds=0.001,
        **changes,
    )


async def run(state, **kwargs):
    return await planner.run_gap_planner(
        {},
        *state,
        None,
        "bank",
        deadline=asyncio.get_running_loop().time() + 2,
        limits=limits(),
        **kwargs,
    )


@pytest.mark.asyncio
async def test_replans_from_validated_results_and_never_repeats_an_action(state, monkeypatch):
    menus = []

    async def choose(actions, gaps, peers, remaining, previous):
        menus.append((list(actions), [g.code for g in gaps]))
        return (
            "retry_notes" if "retry_notes" in actions else actions[0]
        ), "Target the unresolved evidence"

    async def execute(action, pack, accounts, peers, *args, **kwargs):
        if action == "retry_notes":
            accounts["filings"][0]["banking_notes"]["metrics"] = [
                {"metric": "cet1", "scope": "company", "period": "2025-12-31"}
            ]
        return accounts, peers, {"new_evidence": int(action == "retry_notes")}

    monkeypatch.setattr(planner, "choose_action", choose)
    monkeypatch.setattr(gap_actions, "execute_action", execute)
    _, _, audit = await run(state)
    assert [s.action for s in audit.steps] == ["retry_notes", "inspect_filing", "alternative_peers"]
    assert [s.status for s in audit.steps] == ["progress", "no_gain", "no_gain"]
    assert "notes:cet1" not in menus[1][1]
    assert "retry_notes" not in menus[1][0]
    assert [g.code for g in audit.remaining_gaps] == ["eligible_peers"]
    assert state[0]["filings"][0]["banking_notes"]["metrics"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["error", "timeout"])
async def test_failed_action_cannot_mutate_accepted_evidence(state, monkeypatch, failure):
    before = deepcopy(state[0])

    async def choose(actions, *args):
        return (actions[0] if len(actions) == 3 else "stop"), "Try source retrieval"

    async def execute(action, pack, accounts, peers, *args, **kwargs):
        accounts["filings"][0]["figures"].clear()
        if failure == "timeout":
            await asyncio.sleep(10)
        raise ValueError("Unusable source")

    monkeypatch.setattr(planner, "choose_action", choose)
    monkeypatch.setattr(gap_actions, "execute_action", execute)
    accounts, _, audit = await run(state)
    assert accounts == before == state[0]
    assert audit.steps[0].status == ("timed_out" if failure == "timeout" else "failed")
    assert audit.stop_reason == "model_stopped"


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", ["invented_tool", "stop"])
async def test_unavailable_action_and_model_stop_do_not_execute(state, monkeypatch, choice):
    async def choose(*args):
        return choice, "Stop research"

    async def execute(*args, **kwargs):
        pytest.fail("No action should execute")

    monkeypatch.setattr(planner, "choose_action", choose)
    monkeypatch.setattr(gap_actions, "execute_action", execute)
    _, _, audit = await run(state)
    assert not audit.steps
    assert audit.stop_reason == ("invalid_action" if choice == "invented_tool" else "model_stopped")


@pytest.mark.asyncio
async def test_caller_deadline_and_disabled_switch_prevent_model_calls(state, monkeypatch):
    async def choose(*args):
        pytest.fail("No budget for inference")

    monkeypatch.setattr(planner, "choose_action", choose)
    _, _, audit = await planner.run_gap_planner(
        {}, *state, None, "bank", deadline=asyncio.get_running_loop().time() - 1
    )
    assert audit.stop_reason == "budget_exhausted"
    monkeypatch.setenv("EVIDENCE_GAP_PLANNER_ENABLED", "0")
    _, _, audit = await run(state)
    assert not audit.enabled and audit.stop_reason == "disabled"


def test_group_ratios_do_not_close_company_gaps_and_explicit_peers_are_respected(state):
    accounts, peers = state
    accounts["filings"][0]["banking_notes"]["metrics"] = [
        {"metric": "cet1", "scope": "group", "period": "2025-12-31"}
    ]
    peers.selection_mode = "explicit"
    gaps = planner.gaps_for(accounts, peers)
    assert [g.code for g in gaps] == ["notes:cet1"]
    assert planner.available_actions(accounts, peers, gaps, set()) == ["retry_notes"]


def test_eligible_actions_preserve_priority_when_gaps_overlap():
    codes = {"figure:cash", "eligible_peers", "notes:cet1"}
    evidence = dict(verified_filing=True, retryable_peer=True, fresh_regulatory_source=True)

    assert planner.eligible_actions(codes, set(), **evidence) == ["retry_figures"]
    assert planner.eligible_actions(codes, {"retry_figures"}, **evidence) == [
        "retry_peer",
        "supplemental_ratios",
        "retry_notes",
    ]
    assert planner.eligible_actions(codes, {"retry_figures", "retry_peer"}, **evidence) == [
        "inspect_filing",
        "alternative_peers",
        "supplemental_ratios",
        "retry_notes",
    ]


def test_limits_cannot_expand_production_bounds():
    for setting in (
        {"max_actions": 4},
        {"action_seconds": 241},
        {"total_seconds": 601},
        {"decision_seconds": 21},
    ):
        with pytest.raises(ValidationError):
            planner.PlannerLimits(**setting)


@pytest.mark.asyncio
async def test_action_choice_schema_excludes_unavailable_actions(state, monkeypatch):
    from agent_ui import peer_discovery

    async def ask(schema, prompt, **kwargs):
        with pytest.raises(ValidationError):
            schema(action="retry_notes", reason="Unavailable")
        return schema(action="alternative_peers", reason="Find a size-compatible peer")

    monkeypatch.setattr(peer_discovery, "ask_model", ask)
    choice = await planner.choose_action(
        ["alternative_peers"], planner.gaps_for(*state), state[1], 100, []
    )
    assert choice[0] == "alternative_peers"


@pytest.mark.asyncio
async def test_cancellation_propagates_without_mutating_inputs(state, monkeypatch):
    entered = asyncio.Event()

    async def choose(actions, *args):
        return actions[0], "Inspect"

    async def execute(action, pack, accounts, *args, **kwargs):
        accounts.clear()
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(planner, "choose_action", choose)
    monkeypatch.setattr(gap_actions, "execute_action", execute)
    task = asyncio.create_task(run(state))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert state[0]["filings"][0]["figures"]


def test_new_source_does_not_overwrite_existing_metric_or_cross_scope():
    existing = [{"metric": "cet1", "period": "2025", "scope": "company", "value": "14"}]
    incoming = [{**existing[0], "value": "99"}, {**existing[0], "scope": "group", "value": "15"}]
    assert gap_actions.append_verified(existing, incoming, ("metric", "period", "scope")) == 1
    assert existing[0]["value"] == "14" and existing[1]["scope"] == "group"


def test_partial_employee_costs_do_not_close_full_field_gap():
    accounts = {
        "filings": [
            {
                "period": "2025-12-31",
                "document_identity": {"verified": True},
                "page_selection": {"missing_validated_fields": ["employee_costs"]},
                "notes": {"pairs": {"wages_and_salaries": {}, "social_security_costs": {}}},
            }
        ]
    }
    peers = PeerReport(sector="retail", runbook_sha256="test", selection_mode="explicit")
    assert [g.code for g in planner.gaps_for(accounts, peers)] == ["notes:employee_costs"]
    accounts["filings"][0]["notes"]["pairs"].update(pension_costs={}, share_based_payments={})
    assert planner.gaps_for(accounts, peers) == []


@pytest.mark.asyncio
async def test_followup_rejects_changed_source_before_reading(tmp_path, monkeypatch):
    path = tmp_path / "accounts.pdf"
    path.write_bytes(b"changed source")

    async def registry(*args):
        return {
            "items": [
                {
                    "transaction_id": "filing",
                    "description_values": {"made_up_date": "2025-12-31"},
                    "links": {"document_metadata": "https://example.test/metadata"},
                }
            ]
        }

    async def download(*args):
        return path

    monkeypatch.setattr(gap_actions.reader, "download_document", download)

    def forbidden(*args):
        pytest.fail("Changed source must not reach extraction")

    monkeypatch.setattr(gap_actions.reader, "read_statement_pages", forbidden)
    with pytest.raises(ValueError, match="differs"):
        await gap_actions.load_filing(
            {"company_number": "12345678"},
            {
                "url": "https://example.test/filing-history/filing/document",
                "period": "2025-12-31",
                "sha256": "original",
            },
            registry,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("retry", [False, True])
async def test_followup_reads_only_bounded_observed_sections(monkeypatch, retry):
    from agent_ui import banking_notes, filing_peers

    document = {"sha256": "same", "pages": [], "statement_pages": []}
    sections = [
        {"section_id": "observed-a", "title": "Market", "start_page": 10, "end_page": 40},
        {"section_id": "observed-b", "title": "Strategy", "start_page": 50, "end_page": 90},
    ]
    index = {"page_count": 100, "sections": sections, "index_pages": []}

    async def load(*args):
        return None, document

    async def ask(schema, *args, **kwargs):
        with pytest.raises(ValidationError):
            schema(section_ids=["invented"])
        return schema(section_ids=[s["section_id"] for s in sections])

    reads = []

    def read(path, doc, pages):
        reads.extend(pages)
        return []

    monkeypatch.setattr(gap_actions, "load_filing", load)
    monkeypatch.setattr(gap_actions, "build_index", lambda *a: index)
    monkeypatch.setattr(gap_actions, "ranked_sections", lambda *a: sections)
    monkeypatch.setattr(gap_actions, "ask_model", ask)
    monkeypatch.setattr(gap_actions, "read_pages", read)
    monkeypatch.setattr(gap_actions, "cached_pages", lambda *a: {})
    monkeypatch.setattr(filing_peers, "disclosure_passages", lambda *a: [])
    refined = []

    def refine(path, doc, pages):
        refined.extend(pages)
        return doc

    monkeypatch.setattr(gap_actions.reader, "refine_note_pages", refine)
    monkeypatch.setattr(
        banking_notes,
        "extract_banking_notes",
        lambda *a: {
            "metrics": [
                {
                    "metric": "cet1",
                    "page": 10,
                    "scope": "company",
                    "period": "2025-12-31",
                    "value": "15",
                    "scale": 1,
                    "unit": "%",
                    "reporting_basis": "point_in_time",
                    "excerpt": "Company CET1 ratio 15%",
                }
            ],
            "disclosures": [],
        },
    )
    data = {"filings": [{"period": "2025-12-31", "page_selection": {"selected_pages": [10]}}]}
    result = await gap_actions.inspect_sections(
        {"profile": {"company_name": "Example Bank"}},
        data,
        None,
        "bank" if retry else "retail",
        [planner.Gap(code="notes:cet1", description="missing")],
        "retry_notes" if retry else "inspect_filing",
        asyncio.get_running_loop().time() + 10,
    )
    assert reads == list(range(10 if retry else 11, 16)) + list(range(50, 56))
    assert result["new_evidence"] == int(retry)
    assert refined == (list(range(10, 16)) if retry else [])
    assert len(reads) <= 12


def test_note_retry_does_not_count_unrelated_cached_disclosures_as_progress():
    from agent_ui.account_fields import fields_for

    fields = [f for f in fields_for("bank") if f.field_id in {"cet1", "lcr", "nsfr"}]
    notes = {
        "metrics": [{"metric": "cet1", "page": 201}],
        "disclosures": [
            {"topic": "group_funding", "page": 190},
            {"topic": "liquidity_management", "page": 206},
            {"topic": "group_funding", "page": 201},
            {"topic": "capital_scope", "page": 201},
        ],
    }
    selected = gap_actions.targeted_bank_evidence(notes, fields, [201, 260])
    assert selected["metrics"] == notes["metrics"]
    assert selected["disclosures"] == [notes["disclosures"][-1]]


def candidate(number, reason, supported=0):
    from agent_ui.peer_discovery_models import CandidateDecision, CriterionEvidence

    return CandidateDecision(
        name="Candidate " + number,
        company_number=number,
        status="excluded",
        reasons=[reason],
        criteria=[
            CriterionEvidence(
                criterion="product", status="supported", explanation="Source-backed product"
            )
            for _ in range(supported)
        ],
    )


def test_followup_prioritises_partial_peer_over_blind_discovery_and_hard_rejections(state):
    from agent_ui.peer_discovery_models import DiscoveryAudit

    accounts, peers = state
    peers.discovery = DiscoveryAudit(
        candidates=[
            candidate("11111111", "Candidate time budget exhausted"),
            candidate("22222222", "Missing geography evidence", 1),
            candidate("33333333", "No filed accounts within the comparison window", 2),
        ]
    )
    assert [c.company_number for c in gap_actions.retryable_peers(peers)] == [
        "22222222",
        "11111111",
    ]
    menu = planner.available_actions(accounts, peers, planner.gaps_for(accounts, peers), set())
    assert "retry_peer" in menu and "alternative_peers" not in menu and "inspect_filing" not in menu
    assert "alternative_peers" in planner.available_actions(
        accounts, peers, planner.gaps_for(accounts, peers), {"retry_peer"}
    )


@pytest.mark.asyncio
async def test_targeted_peer_retry_reenters_all_gates_for_one_candidate(state, monkeypatch):
    from agent_ui.peer_discovery_models import DiscoveryAudit

    accounts, peers = state
    peers.discovery = DiscoveryAudit(
        candidates=[
            candidate("11111111", "Candidate time budget exhausted"),
            candidate("22222222", "Missing geography", 1),
        ]
    )

    async def collect(pack, data, registry, sector, *, deadline, discovery_override):
        assert [
            (c.company_number, c.status, c.criteria) for c in discovery_override.candidates
        ] == [("22222222", "lead", [])]
        return PeerReport(sector="bank", runbook_sha256="test"), "guidance"

    monkeypatch.setattr(gap_actions, "collect_peer_comparison", collect)
    _, _, detail = await gap_actions.execute_action(
        "retry_peer",
        {},
        accounts,
        peers,
        None,
        "bank",
        [],
        deadline=asyncio.get_running_loop().time() + 10,
    )
    assert detail["target_company_number"] == "22222222"
    assert peers.discovery.candidates[1].criteria  # Prior audit preserved.


def test_only_new_regulatory_sources_offer_supplemental_route(state):
    from agent_ui.peer_discovery_models import BusinessProfile, DiscoveryAudit, PageSource

    accounts, peers = state
    source = PageSource(
        source_id="issuer",
        url="https://bank.example/annual-reports",
        text="Issuer reports",
        kind="page_content",
        retrieved_at="2026-11-22",
    )
    peers.discovery = DiscoveryAudit(
        subject=BusinessProfile(
            company_name="Example Bank",
            company_number="12345678",
            facets=[],
            identity_quotes=[],
            sources=[source],
        )
    )
    assert gap_actions.fresh_regulatory_sources(accounts, peers) == [str(source.url)]
    assert "supplemental_ratios" in planner.available_actions(
        accounts, peers, planner.gaps_for(accounts, peers), set()
    )
    promotional = source.model_copy(
        update={
            "url": "https://bank.example/smart-investor/important-information/",
            "text": "Read our disclosures before choosing an investment. Annual income eligibility.",
        }
    )
    peers.discovery.subject.sources.append(promotional)
    assert gap_actions.fresh_regulatory_sources(accounts, peers) == [str(source.url)]
    accounts["pillar3_attempt"] = {"sources": [str(source.url)]}
    assert gap_actions.fresh_regulatory_sources(accounts, peers) == []
    assert "supplemental_ratios" not in planner.available_actions(
        accounts, peers, planner.gaps_for(accounts, peers), set()
    )


def test_note_gap_describes_missing_items_not_already_validated_pairs():
    accounts = {
        "filings": [
            {
                "document_identity": {"verified": True},
                "page_selection": {
                    "missing_validated_fields": ["employee_costs", "related_parties"]
                },
                "notes": {
                    "pairs": {
                        "wages_and_salaries": {},
                        "social_security_costs": {},
                        "pension_costs": {},
                        "intercompany_payables": {},
                    }
                },
            }
        ]
    }
    gaps = planner.gaps_for(accounts, PeerReport(sector="retail", runbook_sha256="test"))
    assert {g.code: g.missing_items for g in gaps if g.code.startswith("notes:")} == {
        "notes:employee_costs": ["share_based_payments"],
        "notes:related_parties": ["receivable"],
    }


@pytest.mark.asyncio
async def test_scoped_figure_targets_recover_group_ratio_without_company_substitution(monkeypatch):
    from agent_ui import figure_followup, hybrid_accounts, metric_coverage
    from agent_ui.peer_comparison import financial_snapshot
    from agent_ui.peer_models import PeerIdentity

    def fact(value, scope, page):
        return dict(
            value=value,
            scope=scope,
            page=page,
            period="2026-03-28",
            scale=1000000,
            currency="GBP",
            excerpt=f"Published {value}",
        )

    identity = PeerIdentity(
        company_number="00214436",
        company_name="Example retailer",
        sic_codes=[],
        registry_url="https://example.org/profile",
    )
    filing = dict(
        period="2026-03-28",
        sha256="a" * 64,
        url="https://example.org/accounts",
        figures={"total_assets": fact("11032.9", "company", 96)},
        group_figures={
            "revenue": fact("14035.6", "group", 43),
            "total_assets": fact("11131.7", "group", 44),
            "current_assets": fact("2277.8", "group", 44),
        },
    )
    peers = PeerReport(
        sector="retail",
        runbook_sha256="test",
        financial_snapshots=[financial_snapshot(identity, {"filings": [filing]})],
    )
    gaps = planner.gaps_for({}, peers)
    assert not any(
        g.code.startswith("figure:")
        for g in planner.gaps_for({}, peers.model_copy(update={"sector": "bank"}))
    )
    target = next(g for g in gaps if g.scope == "group" and g.metric == "current_liabilities")
    assert (
        target.company_number == "00214436"
        and target.source_pages == [44]
        and target.period == "2026-03-28"
    )
    assert planner.available_actions({}, peers, gaps, set()) == ["retry_figures"]
    assert "retry_figures" not in planner.available_actions({}, peers, gaps, {"retry_figures"})

    async def load(*args):
        return None, {"identity": {"verified": True}, "pages": [], "sha256": "a" * 64}

    async def enrich(filing, document, *args):
        assert document["statement_pages"] == [44, 96]
        filing["group_figures"]["current_liabilities"] = fact("2643.0", "group", 44)
        filing["figures"]["revenue"] = fact("14035.6", "group", 43)

    async def coverage(*args, **kwargs):
        return True

    monkeypatch.setattr(gap_actions, "load_filing", load)
    from agent_ui import document_navigation

    monkeypatch.setattr(document_navigation, "read_pages", lambda *a: [])
    monkeypatch.setattr(gap_actions.reader, "refine_note_pages", lambda path, doc, pages: doc)
    monkeypatch.setattr(hybrid_accounts, "enrich_filing", enrich)
    monkeypatch.setattr(metric_coverage, "retry_coverage", coverage)
    _, result, detail = await figure_followup.recover_figures(
        {}, peers, None, "retail", gaps, asyncio.get_running_loop().time() + 30
    )
    assert detail["new_evidence"] == 1
    assert not any(
        g.metric == "current_liabilities" and g.scope == "group"
        for g in planner.gaps_for({}, result)
    )
    assert any(g.metric == "revenue" and g.scope == "company" for g in planner.gaps_for({}, result))
    assert result.standalone_measurements[0].scope == "group"
    assert round(result.standalone_measurements[0].value, 2) == __import__("decimal").Decimal(
        "0.86"
    )
    assert not result.comparisons and not result.peers
