"""Shared structured request transport; callers own validation, retries and deadlines."""

from typing import NamedTuple

from google.adk.models.llm_request import LlmRequest
from google.genai import types

from .report_harness import report_harness


class ModelResponse(NamedTuple):
    text: str
    finish_reason: str | None
    usage: dict[str, int | None]


def structured_request(prompt, schema, *, max_output_tokens):
    return LlmRequest(
        contents=[types.Content(role="user", parts=[types.Part(text=prompt)])],
        config=types.GenerateContentConfig(
            temperature=0,
            max_output_tokens=max_output_tokens,
            response_mime_type="application/json",
            response_schema=schema,
        ),
    )


async def model_response(model, request, *, error_message, error_type=ValueError):
    """Collect one request, preserving metadata and propagating cancellation unchanged."""
    if isinstance(model, str):
        from google.adk.models.google_llm import Gemini

        model = Gemini(model=model)
    chunks, finish_reason, usage = [], None, {}
    harness = report_harness.get()
    if harness is not None:
        harness.model_calls += 1
    async for response in model.generate_content_async(request, stream=False):
        if response.error_code:
            raise error_type(error_message)
        reason = getattr(response, "finish_reason", None)
        if reason is not None:
            finish_reason = getattr(reason, "value", str(reason))
        metadata = getattr(response, "usage_metadata", None)
        if metadata:
            usage = {
                key: getattr(metadata, key, None)
                for key in ("prompt_token_count", "candidates_token_count", "total_token_count")
            }
        if response.content:
            chunks.extend(part.text for part in response.content.parts or [] if part.text)
    return ModelResponse("".join(chunks), finish_reason, usage)


async def model_text(model, request, *, error_message, error_type=ValueError):
    return (
        await model_response(model, request, error_message=error_message, error_type=error_type)
    ).text
