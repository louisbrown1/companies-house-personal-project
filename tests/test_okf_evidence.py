import asyncio
import json

from okf_overflow_fixture import overflow_document
from test_document_bundles import document
from test_metric_coverage import source

from agent_ui import hybrid_accounts as hybrid
from agent_ui import page_selection as ps
from agent_ui.account_fields import fields_for
from agent_ui.document_bundle import DocumentBundle
from agent_ui.table_interpretation import build_tables


def body(path):
    return json.loads(path.read_text(encoding="utf-8").split("\n---\n", 1)[1])


def test_overflow_prioritises_current_evidence_and_accounts_for_every_row(monkeypatch):
    doc = overflow_document()
    unknown = [
        r for r in hybrid.candidate_rows(doc, "bank") if r["mapping"] not in r["allowed_metrics"]
    ]
    assert len(unknown) > 24
    assert all(c["period"] < "2026" for r in unknown[:24] for c in r["cells"])
    calls = []

    async def partial(rows, kind, context):
        calls.append(rows)
        assert len(context["document_candidates"]) <= 24000
        return {rows[0]["row_id"]: rows[0]["allowed_metrics"][0]}, "completed"

    monkeypatch.setattr(hybrid, "model_mappings", partial)
    _, diagnostics = asyncio.run(
        hybrid.extract_hybrid(doc, "bank", {"period": "2026-03-31", "banking": True}, "2025-03-31")
    )
    audit = diagnostics["row_selection"]
    assert len(calls) == 1 and len(calls[0]) == 14
    assert any(c["period"] == "2026-03-31" for c in calls[0][0]["cells"])
    assert set(audit["deferred"].values()) == {"outside_requested_periods"}
    assert set(audit["mapped"]) | set(audit["unmapped"]) == set(audit["offered"])
    assert set(audit["offered"]).isdisjoint(audit["deferred"])
    assert set(audit["offered"]) | set(audit["deferred"]) == {r["row_id"] for r in unknown}


def test_more_than_24_eligible_rows_have_an_explicit_deferral_reason():
    doc = overflow_document()
    unknown = [
        r for r in hybrid.candidate_rows(doc, "bank") if r["mapping"] not in r["allowed_metrics"]
    ]
    with DocumentBundle(doc) as bundle:
        offered, deferred = hybrid.select_candidates(unknown, set(), bundle, "2026-03-31", set())
        assert len(offered) == 24
        assert len(deferred) == len(unknown) - 24
        assert set(deferred.values()) == {"row_limit"}


def test_under_budget_keeps_the_statement_order():
    doc = document()
    unknown = [
        r for r in hybrid.candidate_rows(doc, "bank") if r["mapping"] not in r["allowed_metrics"]
    ]
    with DocumentBundle(doc) as bundle:
        assert hybrid.select_candidates(unknown, set(), bundle, "2026-03-31", set()) == (
            unknown,
            {},
        )


def test_oversize_candidate_does_not_prevent_smaller_candidate():
    doc = document()
    first, second = hybrid.candidate_rows(doc, "bank")[:2]
    with DocumentBundle(doc) as bundle:
        offered, deferred = hybrid.select_candidates(
            [{**first, "label": "x" * 24000}, second], set(), bundle, "2026-03-31", set()
        )
        assert offered == [second]
        assert deferred == {first["row_id"]: "character_limit"}


def test_table_bundle_keeps_printed_headers_scope_units_and_source_cells():
    doc = source("ms")
    table = next(t for t in build_tables(doc, ["2026-03-28"]) if t["page"] == 96)
    with DocumentBundle(doc) as bundle:
        columns = bundle.statement_table(table)
        filename = f"table-{table['id']}.md"
        stored = body(bundle.path / filename)
        assert stored["columns"] == columns
        assert stored["title"] == table["title"]
        headers = {h["id"]: h["text"] for h in stored["headers"]}
        current = next(c for c in columns if "2026-03-28" in c["periods"])
        assert current["headers"] and all(i in headers for i in current["headers"])
        assert any(s["scope"] == "company" and s["text"] for s in current["scopes"])
        assert any(u["scale"] == 1000000 and u["text"] for u in current["units"])
        cell = next(iter(stored["rows"][0]["cells"].values()))
        assert cell["id"] and cell["text"]
        assert f"]({filename})" in (bundle.path / "index.md").read_text(encoding="utf-8")


def test_gemma_receives_sections_from_bundle(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from google.genai import types
    from test_page_selection import INDEX

    index = {**INDEX, "index_pages": [80, 91], "index_truncated": True}
    with DocumentBundle(document()) as bundle:
        shared = bundle.navigation(index)
        stored = body(bundle.path / "navigation.md")

        class Model:
            async def generate_content_async(self, request, stream=False):
                prompt = request.contents[0].parts[0].text
                payload = json.loads(prompt[prompt.index('{"fields":') :])
                assert sorted(payload["index"], key=lambda s: s["id"]) == stored["sections"]
                assert payload["coverage"] == {
                    "pages_indexed": 2,
                    "document_pages": 100,
                    "truncated": True,
                }
                yield SimpleNamespace(
                    error_code=None,
                    finish_reason=None,
                    content=types.Content(
                        parts=[
                            types.Part(
                                text=json.dumps(
                                    {
                                        "selections": [],
                                        "unresolved": [payload["fields"][0]["field_id"]],
                                    }
                                )
                            )
                        ]
                    ),
                )

        monkeypatch.setattr(ps, "section_entries", lambda _: 1 / 0)
        monkeypatch.setattr(ps.accounts, "CACHE", tmp_path)
        monkeypatch.setattr(ps, "agent_model", lambda: Model())
        _, audit = asyncio.run(
            ps.propose_batch(
                shared, fields_for("bank")[:1], ps.load_context("bank", root=ps.RUNBOOKS)
            )
        )
        assert audit["status"] == "completed"


def test_full_single_choice_requires_a_boolean_for_every_offered_row(monkeypatch, tmp_path):
    from datetime import date
    from types import SimpleNamespace

    import pytest

    context = hybrid.load_context("bank", today=date(2026, 11, 15))
    rows = [r for r in hybrid.candidate_rows(overflow_document(), "bank") if not r["mapping"]][:24]
    keys = [f"r{i}" for i in range(1, 25)]
    complete = dict.fromkeys(keys, False)
    complete["r24"] = True
    monkeypatch.setattr(hybrid, "CACHE", tmp_path)

    class Model:
        async def generate_content_async(self, request, stream=False):
            assert request.config.max_output_tokens == 1024
            assert list(request.config.response_schema.model_fields) == keys
            prompt = request.contents[0].parts[0].text
            assert "Banking accounts interpretation" in prompt
            assert "Common accounts interpretation" in prompt
            assert "\n| r1 |" in prompt and "\n| r24 |" in prompt
            yield SimpleNamespace(
                error_code=None,
                content=SimpleNamespace(parts=[SimpleNamespace(text=json.dumps(reply))]),
            )

    monkeypatch.setattr(hybrid, "agent_model", Model)
    for reply in ({"r1": True}, {**complete, "r25": False}, {**complete, "r24": "true"}):
        with pytest.raises(ValueError):
            asyncio.run(hybrid.model_mappings(rows, "bank", context))
        assert not list(tmp_path.glob("*model-mappings.json"))
    reply = complete
    expected = {rows[-1]["row_id"]: rows[-1]["allowed_metrics"][0]}
    assert asyncio.run(hybrid.model_mappings(rows, "bank", context)) == (expected, "completed")
    assert asyncio.run(hybrid.model_mappings(rows, "bank", context)) == (expected, "cached")


def test_overflow_decisions_retain_company_deposits_cash_and_operating_cash_flow(
    monkeypatch, tmp_path
):
    from types import SimpleNamespace

    calls = []

    class Model:
        async def generate_content_async(self, request, stream=False):
            prompt = request.contents[0].parts[0].text
            decisions = {}
            for line in prompt.splitlines():
                if line.startswith("| r"):
                    _, key, _, label, metric, *_ = (s.strip() for s in line.split("|"))
                    decisions[key] = metric in {
                        "customer_deposits",
                        "cash",
                        "operating_cash_flow",
                    }
            calls.append(len(decisions))
            yield SimpleNamespace(
                error_code=None,
                content=SimpleNamespace(parts=[SimpleNamespace(text=json.dumps(decisions))]),
            )

    monkeypatch.setattr(hybrid, "agent_model", Model)
    monkeypatch.setattr(hybrid, "CACHE", tmp_path)
    period = "2026-03-31"
    facts, audit = asyncio.run(
        hybrid.extract_hybrid(
            overflow_document(), "bank", {"period": period, "banking": True}, "2025-03-31"
        )
    )
    assert calls == [14]
    assert set(audit["row_selection"]["unmapped"].values()) == {"declined_by_mapper"}
    assert len(audit["row_selection"]["deferred"]) == 28
    for metric, value, page in (
        ("customer_deposits", "20496140", 428),
        ("cash", "3716428", 429),
        ("operating_cash_flow", "-681789", 429),
    ):
        fact = facts["company", period, metric]
        assert (fact["value"], fact["scale"], fact["page"]) == (value, 1000, page)
        assert fact["source_row"] in audit["row_selection"]["accepted_rows"]
