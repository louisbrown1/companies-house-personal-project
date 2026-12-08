import asyncio
from copy import deepcopy
from datetime import date

import pytest

from agent_ui import registry_relationships as registry
from agent_ui.credit_memo_inputs import EvidenceReview
from agent_ui.evidence_graph import EvidenceGraph

NUMBER = "01234567"
TODAY = date(2026, 11, 26)


def pack():
    return {
        "company_number": NUMBER,
        "profile": {"company_number": NUMBER},
        "charges": {
            "items": [
                {
                    "charge_code": "c1",
                    "status": "outstanding",
                    "links": {"self": f"/company/{NUMBER}/charges/c1"},
                    "persons_entitled": [{"name": "Example Lender"}],
                    "particulars": {
                        "contains_floating_charge": True,
                        "contains_negative_pledge": True,
                    },
                }
            ],
            "total_count": 1,
        },
        "psc": {
            "items": [
                {
                    "name": "Example Controller",
                    "natures_of_control": ["ownership-of-shares-25-to-50-percent"],
                    "links": {
                        "self": f"/company/{NUMBER}/persons-with-significant-control/individual/p1"
                    },
                }
            ],
            "total_results": 1,
            "start_index": 0,
        },
        "officers": {
            "items": [
                {
                    "name": "Example Director",
                    "officer_role": "director",
                    "appointed_on": "2020-01-01",
                    "links": {
                        "self": f"/company/{NUMBER}/appointments/a1",
                        "officer": {"appointments": "/officers/officer1/appointments"},
                    },
                }
            ],
            "total_results": 1,
            "start_index": 0,
        },
    }


def reviewed(rows):
    return {r["id"]: EvidenceReview(status="confirmed") for r in rows}


def test_registry_records_keep_source_dates_types_and_limits_of_inference():
    rows = registry.registry_rows(pack(), TODAY)
    assert len(rows) == 6
    charge = next(registry.validate_row(r) for r in rows if r["metric"] == "registry_charge")
    assert charge.floating_charge and charge.negative_pledge and charge.fixed_charge is None
    text = " ".join(r["excerpt"] for r in rows)
    assert (
        "not exact percentages" in text
        and "not competence" in text
        and "ranking or enforceability" in text
    )
    assert all(r["period"] == "2026-11-26" for r in rows)
    assert all(c.status == "evidenced" for c in registry.checks(rows, reviewed(rows)))


@pytest.mark.parametrize(
    "response,expected",
    [
        (None, "unavailable"),
        ({"items": [], "total_count": 0}, "complete"),
        ({"items": [], "total_count": 2}, "partial"),
        ({"items": [], "total_count": 0, "start_index": 10}, "partial"),
        ({"items": [], "error": "timeout"}, "unavailable"),
    ],
)
def test_no_registered_charges_requires_a_complete_successful_collection(response, expected):
    rows = registry.collection_rows(NUMBER, "charge", response, TODAY)
    r = registry.validate_row(rows[-1])
    assert r.collection == expected
    assert ("No registered charges returned" in rows[-1]["excerpt"]) == (expected == "complete")
    assert "absence of debt" in rows[-1]["excerpt"] if expected == "complete" else True


def test_wrong_identity_invalid_source_and_tampered_summary_do_not_enter_graph(tmp_path):
    data = pack()
    data["profile"]["company_number"] = "99999999"
    with pytest.raises(ValueError):
        registry.registry_rows(data, TODAY)
    rows = registry.registry_rows(pack(), TODAY)
    bad = deepcopy(rows[0])
    bad["excerpt"] = "No debt and no security restrictions."
    with pytest.raises(ValueError):
        registry.validate_row(bad)
    record = deepcopy(rows[0]["registry_record"])
    record["source_url"] = record["source_url"].replace(NUMBER, "99999999")
    with pytest.raises(ValueError):
        registry.Record.model_validate(record)
    with EvidenceGraph(tmp_path / "graph.db") as graph:
        snapshot = graph.ingest([bad], reviewed([bad]))
        assert graph.registry_records(snapshot, NUMBER) == []
        assert bad["id"] in graph.skipped


def test_registry_graph_relationships_never_become_financial_reporting_context(tmp_path):
    rows = registry.registry_rows(pack(), TODAY)
    reviews = reviewed(rows)
    with EvidenceGraph(tmp_path / "graph.db") as graph:
        snapshot = graph.ingest(rows, reviews)
        assert len(graph.registry_records(snapshot, NUMBER)) == 6
        relations = {
            r[0]
            for r in graph.db.execute("select relation from edges where snapshot=?", (snapshot,))
        }
        assert {"registered_charge", "controlled_by", "has_appointment"} <= relations
        assert "in_reporting_context" not in relations
        assert graph.registry_records(snapshot, "99999999") == []
        reviews[rows[0]["id"]] = EvidenceReview(status="excluded", reason="Not accepted")
        excluded = graph.ingest(rows, reviews)
        assert rows[0]["id"] not in {r["id"] for r in graph.registry_records(excluded, NUMBER)}
        assert (
            graph.related(
                snapshot,
                [rows[0]["id"]],
                "company",
                "2025-04-30",
                rows[0]["url"],
                ("registry_charge",),
            )
            == []
        )


def test_unreviewed_detail_cannot_close_collection_question():
    rows = registry.registry_rows(pack(), TODAY)
    reviews = {
        r["id"]: EvidenceReview(status="confirmed")
        for r in rows
        if r["metric"].endswith("_coverage")
    }
    assert all(c.status == "partial" for c in registry.checks(rows, reviews))


@pytest.mark.parametrize("failure", [False, True])
def test_other_appointments_follow_source_ids_with_bounded_and_explicit_coverage(failure):
    rows = registry.registry_rows(pack(), TODAY)
    calls = []

    async def tool(name, args):
        calls.append((name, args))
        if failure:
            raise TimeoutError()
        return {
            "items": [
                {
                    "appointed_to": {
                        "company_number": "76543210",
                        "company_name": "Another Company",
                    },
                    "officer_role": "director",
                    "appointed_on": "2021-01-01",
                }
            ],
            "total_results": 9,
            "start_index": 0,
        }

    enriched = asyncio.run(registry.enrich_appointments(rows, tool))
    assert calls == [("officer_appointments", {"officer_id": "officer1", "items_per_page": 20})]
    coverage = next(
        registry.validate_row(r)
        for r in enriched
        if r["metric"] == "registry_other_appointments_coverage"
    )
    assert coverage.collection == ("unavailable" if failure else "partial")
    if not failure:
        r = next(r for r in enriched if r["metric"] == "registry_other_appointment")
        assert (
            r["company_number"] == NUMBER
            and r["registry_record"]["related_company_number"] == "76543210"
        )
        assert "not competence, integrity or a group relationship" in r["excerpt"]


def test_registry_context_informs_campari_without_changing_approval_or_financial_history(
    monkeypatch, tmp_path
):
    from fixture_credit import COMPANY, FACILITY, assessment, bm_evidence

    from agent_ui import evidence_graph, memo_context

    monkeypatch.setattr(evidence_graph, "DEFAULT_PATH", tmp_path / "graph.db")
    data = pack()
    number = COMPANY["company_number"]
    data["company_number"] = number
    data["profile"]["company_number"] = number
    for key in ("charges", "psc", "officers"):
        for item in data[key]["items"]:
            item["links"]["self"] = item["links"]["self"].replace(NUMBER, number)
    financial = bm_evidence()
    base = assessment(financial)
    rows = financial + registry.registry_rows(data, TODAY)
    reviews = reviewed(rows)
    result = assessment(rows, reviews=reviews)
    assert result.recommendation == base.recommendation
    assert all(c.status == "evidenced" for c in result.registry_checks)
    p = memo_context.build_packages(COMPANY, FACILITY, result, rows, reviews)
    assert any(
        x.graph_linked and "PSC" in x.text for s in p if s.section == "character" for x in s.points
    )
    assert any(
        "Registered charge" in x.text for s in p if s.section == "insurance" for x in s.points
    )
    assert not any(
        "registry_" in e for s in p if s.scope == "group" for x in s.points for e in x.evidence_ids
    )


def test_refresh_preserves_financial_reviews_but_revokes_changed_registry_and_campari_approval():
    rows = registry.registry_rows(pack(), TODAY)
    financial = {"id": "financial", "metric": "cash"}
    workspace = {
        "rows": [financial, *rows],
        "reviews": {
            **{r["id"]: {"status": "confirmed"} for r in rows},
            "financial": {"status": "confirmed"},
        },
        "revision": 2,
        "draft": {"old": True},
        "facility": {"campari_reviews": {"character": {"reviewed": True}}},
    }
    changed = pack()
    changed["charges"]["items"][0]["status"] = "fully-satisfied"
    updated = registry.merge_workspace(workspace, registry.registry_rows(changed, TODAY))
    charge = next(r for r in rows if r["metric"] == "registry_charge")
    assert charge["id"] not in updated["reviews"]
    assert updated["reviews"]["financial"] == {"status": "confirmed"}
    assert updated["draft"] is None and updated["revision"] == 3
    assert not updated["facility"]["campari_reviews"]["character"]["reviewed"]
    assert workspace["draft"] == {"old": True}


def test_malformed_registry_record_is_not_used_as_campari_evidence():
    from fixture_credit import assessment, bm_evidence

    rows = registry.registry_rows(pack(), TODAY)
    rows[0]["excerpt"] = "The borrower has no debt."
    combined = bm_evidence() + rows
    a = assessment(combined, reviews=reviewed(combined))
    assert rows[0]["id"] not in {e.evidence_id for e in a.campari.insurance.evidence}


def test_public_review_links_do_not_require_an_api_key_but_preserve_api_provenance():
    rows = registry.registry_rows(pack(), TODAY)
    for r in rows:
        assert r["url"].startswith("https://find-and-update.company-information.service.gov.uk/")
        assert r["registry_record"]["source_url"].startswith(registry.API)
        registry.validate_row(r)
