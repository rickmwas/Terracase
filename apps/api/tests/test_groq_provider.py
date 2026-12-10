"""
Tests for the Groq assessment/LLM providers and RAG-grounded assessment (R5).
"""
from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import httpx
import pytest

from app.core.config import Settings
from app.services.ai import (
    AssessmentProviderError,
    GroqAssessmentProvider,
    GroqLLMProvider,
    StructuredAssessment,
    UnconfiguredAssessmentProvider,
    get_assessment_provider,
    get_llm_provider,
)


# ---------------------------------------------------------------------------
# Mock httpx transport that returns a canned Groq response
# ---------------------------------------------------------------------------

def _groq_response(content: dict) -> httpx.Response:
    return httpx.Response(
        200,
        json={"choices": [{"message": {"content": json.dumps(content)}}]},
        request=httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions"),
    )


_VALID_ASSESSMENT = {
    "status": "complete",
    "completeness_score": 85,
    "missing_information": [],
    "missing_documents": [],
    "clarification_questions": ["What date was the settlement received?"],
    "extracted_key_information": {"advocate_named": True},
    "explanation": "The complaint identifies the advocate and the conduct.",
    "jurisdiction_concern": None,
    "confidence": "medium",
}


# ---------------------------------------------------------------------------
# Factory — provider selection
# ---------------------------------------------------------------------------

def _settings(provider: str, key: str | None, approved: bool = True) -> Settings:
    return Settings(
        _env_file=None,
        ai_provider=provider,
        ai_api_key=key,
        ai_external_processing_approved=approved,
    )


def test_factory_returns_groq_when_configured():
    provider = get_assessment_provider(_settings("groq", "gsk_test_key"))
    assert isinstance(provider, GroqAssessmentProvider)
    assert provider.name == "groq"
    assert provider.model == "llama-3.1-8b-instant"


def test_factory_returns_unconfigured_groq_without_key():
    provider = get_assessment_provider(_settings("groq", None))
    assert isinstance(provider, UnconfiguredAssessmentProvider)
    assert "AI_API_KEY" in provider.explanation or "Groq" in provider.explanation


def test_factory_returns_unconfigured_when_external_processing_not_approved():
    provider = get_assessment_provider(_settings("groq", "gsk_test_key", approved=False))
    assert isinstance(provider, UnconfiguredAssessmentProvider)


def test_llm_factory_returns_groq():
    provider = get_llm_provider(_settings("groq", "gsk_test_key"))
    assert isinstance(provider, GroqLLMProvider)


def test_llm_factory_groq_without_key_is_unconfigured():
    from app.services.ai import UnconfiguredLLMProvider
    provider = get_llm_provider(_settings("groq", None))
    assert isinstance(provider, UnconfiguredLLMProvider)


# ---------------------------------------------------------------------------
# GroqAssessmentProvider — request construction and response parsing
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_assessment_request_includes_institutional_context():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("authorization")
        return _groq_response(_VALID_ASSESSMENT)

    transport = httpx.MockTransport(handler)
    provider = GroqAssessmentProvider(
        api_key="gsk_test_key",
        model="llama-3.1-8b-instant",
        timeout=5.0,
        max_retries=0,
        transport=transport,
    )

    result = await provider.assess({
        "title": "Funds not accounted",
        "description": "Advocate withheld settlement proceeds.",
        "category": "Failure to account",
        "document_count": 2,
        "institutional_context": [
            {
                "citation_code": "ADVACT-S.63",
                "content": "The tribunal may direct an advocate to refund fees and account for client money.",
                "source": "institutional",
            }
        ],
    })

    assert isinstance(result, StructuredAssessment)
    assert result.status == "complete"
    assert captured["url"] == "https://api.groq.com/openai/v1/chat/completions"
    assert captured["auth"] == "Bearer gsk_test_key"
    # The system prompt must carry the grounding block
    system = captured["body"]["messages"][0]["content"]
    assert "ADVACT-S.63" in system
    assert "refund fees" in system
    assert captured["body"]["model"] == "llama-3.1-8b-instant"
    assert captured["body"]["response_format"] == {"type": "json_object"}


@pytest.mark.asyncio
async def test_assessment_without_context_omits_grounding_block():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return _groq_response(_VALID_ASSESSMENT)

    transport = httpx.MockTransport(handler)
    provider = GroqAssessmentProvider(
        api_key="gsk_test_key", model="llama-3.1-8b-instant",
        timeout=5.0, max_retries=0, transport=transport,
    )
    await provider.assess({"title": "t", "description": "d", "category": "c"})

    system = captured["body"]["messages"][0]["content"]
    assert "retrieved institutional references" not in system


@pytest.mark.asyncio
async def test_assessment_raises_on_invalid_schema():
    bad = {"status": "not_a_status", "explanation": "x"}

    def handler(request: httpx.Request) -> httpx.Response:
        return _groq_response(bad)

    transport = httpx.MockTransport(handler)
    provider = GroqAssessmentProvider(
        api_key="gsk_test_key", model="llama-3.1-8b-instant",
        timeout=5.0, max_retries=0, transport=transport,
    )
    with pytest.raises(AssessmentProviderError, match="failed validation"):
        await provider.assess({"title": "t", "description": "d", "category": "c"})


@pytest.mark.asyncio
async def test_assessment_raises_on_http_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "bad key"}, request=request)

    transport = httpx.MockTransport(handler)
    provider = GroqAssessmentProvider(
        api_key="gsk_test_key", model="llama-3.1-8b-instant",
        timeout=5.0, max_retries=0, transport=transport,
    )
    with pytest.raises(AssessmentProviderError, match="rejected"):
        await provider.assess({"title": "t", "description": "d", "category": "c"})


# ---------------------------------------------------------------------------
# GroqLLMProvider — generate / generate_structured
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_llm_generate_returns_content():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "ready"}}]},
            request=request,
        )

    provider = GroqLLMProvider(
        api_key="gsk_test_key", model="llama-3.1-8b-instant",
        timeout=5.0, max_retries=0, transport=httpx.MockTransport(handler),
    )
    text = await provider.generate("Say ready", system_prompt="be terse")
    assert text == "ready"


@pytest.mark.asyncio
async def test_llm_generate_structured_validates():
    def handler(request: httpx.Request) -> httpx.Response:
        return _groq_response(_VALID_ASSESSMENT)

    provider = GroqLLMProvider(
        api_key="gsk_test_key", model="llama-3.1-8b-instant",
        timeout=5.0, max_retries=0, transport=httpx.MockTransport(handler),
    )
    result = await provider.generate_structured("{}", StructuredAssessment)
    assert result.status == "complete"


@pytest.mark.asyncio
async def test_llm_generate_structured_rejects_invalid():
    def handler(request: httpx.Request) -> httpx.Response:
        return _groq_response({"status": "nope", "explanation": "x"})

    provider = GroqLLMProvider(
        api_key="gsk_test_key", model="llama-3.1-8b-instant",
        timeout=5.0, max_retries=0, transport=httpx.MockTransport(handler),
    )
    with pytest.raises(AssessmentProviderError, match="schema validation"):
        await provider.generate_structured("{}", StructuredAssessment)
