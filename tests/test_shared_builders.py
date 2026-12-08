"""Shared mechanics must preserve provenance and leave feature validation intact."""

import asyncio
from types import SimpleNamespace

import pytest
from pydantic import BaseModel, ValidationError

from agent_ui.evidence_builder import append_evidence
from agent_ui.structured_model import model_response, model_text, structured_request
from agent_ui.validation import ReportValidationError


def fields(**changes):
    return {
        "claim": "company_name",
        "source": {"url": "https://example.com/accounts#page=3", "kind": "companies_house_api"},
        "verbatim_excerpt": "Example company",
        "structured_fact": {"company_name": "Example company"},
        "confidence": 0.8,
        **changes,
    }


@pytest.mark.parametrize(
    "kind,confidence",
    [("companies_house_api", 1), ("other", 0.95), ("review_site", 0), ("search_result", 0)],
)
def test_evidence_builder_preserves_source_and_allocates_ids(kind, confidence):
    evidence, group = [], []
    payload = fields(
        source={"url": "https://example.com/accounts#page=3", "kind": kind}, confidence=confidence
    )
    assert append_evidence(evidence, group=group, **payload) == "ev_001"
    assert append_evidence(evidence, group=group, **payload) == "ev_002"
    assert evidence[0].model_dump(mode="json") == {"evidence_id": "ev_001", **payload}
    evidence.pop(0)
    assert append_evidence(evidence, group=group, **payload) == "ev_003"
    assert group == ["ev_001", "ev_002", "ev_003"]


@pytest.mark.parametrize(
    "invalid",
    [
        {"source": {"url": "javascript:alert(1)", "kind": "other"}},
        {"confidence": 1.1},
        {"structured_fact": {"unrelated": "wrong claim"}},
        {
            "claim": "banking_regulatory_metric",
            "structured_fact": {"banking_regulatory_metric": {"scope": "invented"}},
        },
    ],
)
def test_evidence_builder_validates_before_mutating(invalid):
    evidence, group = [], []
    append_evidence(evidence, group=group, **fields())
    before = evidence.copy(), group.copy()
    with pytest.raises(ValidationError):
        append_evidence(evidence, group=group, **fields(**invalid))
    assert (evidence, group) == before
    assert append_evidence(evidence, group=group, **fields()) == "ev_002"


class Selection(BaseModel):
    selected_ids: list[str]


def response(*texts, **metadata):
    return SimpleNamespace(
        error_code=None,
        content=SimpleNamespace(parts=[SimpleNamespace(text=t) for t in texts]),
        **metadata,
    )


class Model:
    def __init__(self, *responses):
        self.responses = responses
        self.calls = []

    async def generate_content_async(self, request, stream):
        self.calls.append((request, stream))
        for item in self.responses:
            yield item


@pytest.mark.parametrize("tokens", [64, 128, 384, 500, 650, 1024, 1100])
def test_structured_request_preserves_schema_limits_and_has_no_tools(tokens):
    request = structured_request("Select evidence", Selection, max_output_tokens=tokens)
    assert request.config.response_schema is Selection
    assert request.config.response_mime_type == "application/json"
    assert request.config.temperature == 0
    assert request.config.max_output_tokens == tokens
    assert not request.config.tools
    assert request.contents[0].role == "user"
    assert request.contents[0].parts[0].text == "Select evidence"


@pytest.mark.asyncio
async def test_model_response_collects_parts_and_metadata_without_validating_content():
    model = Model(
        response("not ", None),
        response(
            "JSON",
            finish_reason=SimpleNamespace(value="MAX_TOKENS"),
            usage_metadata=SimpleNamespace(
                prompt_token_count=7, candidates_token_count=2, total_token_count=9
            ),
        ),
        SimpleNamespace(error_code=None, content=None),
    )
    request = structured_request("Prompt", Selection, max_output_tokens=64)
    result = await model_response(model, request, error_message="Failed")
    assert result.text == "not JSON"  # Parsing and truncation policy belong to callers.
    assert result.finish_reason == "MAX_TOKENS"
    assert result.usage == {
        "prompt_token_count": 7,
        "candidates_token_count": 2,
        "total_token_count": 9,
    }
    assert model.calls == [(request, False)]
    assert await model_text(Model(), request, error_message="Failed") == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("error_type", [ValueError, ReportValidationError])
async def test_model_error_discards_partial_response_without_retry(error_type):
    model = Model(response("partial"), SimpleNamespace(error_code="FAILED", content=None))
    with pytest.raises(error_type, match="Feature failure"):
        await model_text(model, object(), error_message="Feature failure", error_type=error_type)
    assert len(model.calls) == 1


@pytest.mark.asyncio
async def test_report_harness_counts_each_model_request_even_when_it_fails():
    from agent_ui.report_harness import ReportHarness, report_harness

    audit = ReportHarness("vega_control")
    token = report_harness.set(audit)
    try:
        assert await model_text(Model(response("ok")), object(), error_message="Failed") == "ok"
        with pytest.raises(ValueError, match="Failed"):
            await model_text(
                Model(SimpleNamespace(error_code="FAILED", content=None)),
                object(),
                error_message="Failed",
            )
        assert audit.model_calls == 2
    finally:
        report_harness.reset(token)


@pytest.mark.asyncio
async def test_model_request_respects_caller_deadline_and_cancellation():
    stopped = asyncio.Event()

    class SlowModel:
        async def generate_content_async(self, request, stream):
            try:
                await asyncio.Event().wait()
                yield response("unreachable")
            finally:
                stopped.set()

    with pytest.raises(TimeoutError):
        await asyncio.wait_for(
            model_text(SlowModel(), object(), error_message="Failed"), timeout=0.01
        )
    assert stopped.is_set()
