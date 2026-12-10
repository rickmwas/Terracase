import asyncio
import hashlib
import json
import math
import re
import time
from typing import Protocol, TypeVar

import httpx
from pydantic import BaseModel, Field, ValidationError

from app.core.config import Settings, get_settings

TModel = TypeVar("TModel", bound=BaseModel)


class StructuredAssessment(BaseModel):
    status: str = Field(pattern=r"^(pending|unavailable|incomplete|complete|requires_clarification|potentially_out_of_scope)$")
    completeness_score: int | None = Field(default=None, ge=0, le=100)
    missing_information: list[str] = Field(default_factory=list)
    missing_documents: list[str] = Field(default_factory=list)
    unclear_statements: list[str] = Field(default_factory=list)
    clarification_questions: list[str] = Field(default_factory=list)
    extracted_key_information: dict = Field(default_factory=dict)
    explanation: str
    jurisdiction_concern: str | None = None
    confidence: str = Field(default="unknown")


class AssessmentProvider(Protocol):
    name: str

    async def assess(self, complaint: dict) -> StructuredAssessment: ...


class AssessmentProviderError(Exception):
    pass


class ProviderHealthStatus(BaseModel):
    provider: str
    healthy: bool
    detail: str
    latency_ms: int | None = None


class UnconfiguredAssessmentProvider:
    name = "unconfigured"

    def __init__(self, explanation: str = "Automated assessment is not configured.") -> None:
        self.explanation = explanation

    async def assess(self, complaint: dict) -> StructuredAssessment:
        return StructuredAssessment(
            status="pending",
            completeness_score=None,
            missing_information=[],
            missing_documents=[],
            unclear_statements=[],
            clarification_questions=[],
            extracted_key_information={},
            explanation=self.explanation,
            jurisdiction_concern=None,
            confidence="unknown",
        )


class _JsonAssessmentProvider:
    name: str
    endpoint: str

    def __init__(
        self,
        api_key: str,
        model: str,
        timeout: float,
        max_retries: int,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self.max_retries = max_retries
        self.transport = transport

    def headers(self) -> dict[str, str]:
        raise NotImplementedError

    def request_body(self, complaint: dict) -> dict:
        raise NotImplementedError

    def response_text(self, body: dict) -> str:
        raise NotImplementedError

    async def assess(self, complaint: dict) -> StructuredAssessment:
        try:
            response_body = await self._request(complaint)
            text = self.response_text(response_body)
            return StructuredAssessment.model_validate_json(text)
        except ValidationError as exc:
            raise AssessmentProviderError(
                f"{self.name} returned an assessment that failed validation."
            ) from exc

    async def _request(self, complaint: dict) -> dict:
        request_body = self.request_body(complaint)
        last_error: Exception | None = None

        for attempt in range(self.max_retries + 1):
            try:
                async with httpx.AsyncClient(
                    timeout=self.timeout,
                    transport=self.transport,
                ) as client:
                    response = await client.post(
                        self.endpoint,
                        headers=self.headers(),
                        json=request_body,
                    )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = exc
                if attempt < self.max_retries:
                    await asyncio.sleep(0.25 * (2**attempt))
                    continue
                raise AssessmentProviderError(
                    f"{self.name} could not be reached or timed out."
                ) from exc

            if response.status_code in {408, 429, 500, 502, 503, 504}:
                last_error = AssessmentProviderError(
                    f"{self.name} returned a temporary service error."
                )
                if attempt < self.max_retries:
                    await asyncio.sleep(0.25 * (2**attempt))
                    continue
                raise last_error

            if not response.is_success:
                raise AssessmentProviderError(
                    f"{self.name} rejected the assessment request (HTTP {response.status_code})."
                )

            try:
                body = response.json()
            except ValueError as exc:
                raise AssessmentProviderError(
                    f"{self.name} returned an invalid response."
                ) from exc
            if not isinstance(body, dict):
                raise AssessmentProviderError(
                    f"{self.name} returned an invalid response."
                )
            return body

        raise AssessmentProviderError(
            f"{self.name} could not complete the assessment."
        ) from last_error


class OpenAIAssessmentProvider(_JsonAssessmentProvider):
    name = "openai"
    endpoint = "https://api.openai.com/v1/chat/completions"

    def headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    def request_body(self, complaint: dict) -> dict:
        schema = json.dumps(StructuredAssessment.model_json_schema())
        content = json.dumps(complaint, ensure_ascii=False)
        return {
            "model": self.model,
            "response_format": {"type": "json_object"},
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "Assess the supplied complaint for completeness. Return only a "
                        "JSON object conforming to this schema: " + schema
                        + ". Do not decide liability, eligibility, or an institutional "
                        "outcome. Use status pending only when the assessment cannot be "
                        "made. State uncertainty in explanation and keep confidence "
                        "conservative."
                    ),
                },
                {"role": "user", "content": content},
            ],
        }

    def response_text(self, body: dict) -> str:
        try:
            text = body["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise AssessmentProviderError(
                "OpenAI returned no assessment content."
            ) from exc
        if not isinstance(text, str) or not text.strip():
            raise AssessmentProviderError("OpenAI returned no assessment content.")
        return text


class GeminiAssessmentProvider(_JsonAssessmentProvider):
    name = "gemini"

    def __init__(self, api_key: str, model: str, **kwargs) -> None:
        super().__init__(api_key=api_key, model=model, **kwargs)
        self.endpoint = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model}:generateContent"
        )

    def headers(self) -> dict[str, str]:
        return {
            "x-goog-api-key": self.api_key,
            "Content-Type": "application/json",
        }

    def request_body(self, complaint: dict) -> dict:
        schema = json.dumps(StructuredAssessment.model_json_schema())
        prompt = (
            "Assess this complaint for completeness and return only a JSON object "
            f"conforming to this schema: {schema}. Do not decide liability, eligibility, "
            "or an institutional outcome. State uncertainty and use conservative "
            "confidence. Complaint: "
            + json.dumps(complaint, ensure_ascii=False)
        )
        return {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json"},
        }

    def response_text(self, body: dict) -> str:
        try:
            text = body["candidates"][0]["content"]["parts"][0]["text"]
        except (KeyError, IndexError, TypeError) as exc:
            raise AssessmentProviderError(
                "Gemini returned no assessment content."
            ) from exc
        if not isinstance(text, str) or not text.strip():
            raise AssessmentProviderError("Gemini returned no assessment content.")
        return text


class GroqAssessmentProvider(_JsonAssessmentProvider):
    """
    Groq free-tier assessment provider (OpenAI-compatible API).

    Endpoint: https://api.groq.com/openai/v1/chat/completions
    Default model: llama-3.1-8b-instant (free tier: 14,400 req/day).
    Supports JSON response format, so the shared validation path works.
    """

    name = "groq"
    endpoint = "https://api.groq.com/openai/v1/chat/completions"

    def __init__(self, api_key: str, model: str, **kwargs) -> None:
        super().__init__(api_key=api_key, model=model, **kwargs)

    def headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    def request_body(self, complaint: dict) -> dict:
        schema = json.dumps(StructuredAssessment.model_json_schema())
        content = json.dumps(complaint, ensure_ascii=False)
        institutional_context = complaint.get("institutional_context") or []
        context_block = ""
        if institutional_context:
            cited = "\n\n".join(
                f"[{i + 1}] ({item.get('citation_code') or 'reference'}) {item.get('content', '')[:600]}"
                for i, item in enumerate(institutional_context)
            )
            context_block = (
                "Ground your assessment in these retrieved institutional references. "
                "Cite the reference number in explanation when relevant.\n\n" + cited + "\n\n"
            )
        return {
            "model": self.model,
            "response_format": {"type": "json_object"},
            "temperature": 0.1,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "Assess the supplied complaint for completeness. "
                        + context_block
                        + "Return only a JSON object conforming to this schema: "
                        + schema
                        + ". Do not decide liability, eligibility, or an institutional "
                        "outcome. Use status pending only when the assessment cannot "
                        "be made. State uncertainty in explanation and keep confidence "
                        "conservative. This output is an unverified AI-assisted draft "
                        "for human review."
                    ),
                },
                {"role": "user", "content": content},
            ],
        }

    def response_text(self, body: dict) -> str:
        try:
            text = body["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise AssessmentProviderError(
                "Groq returned no assessment content."
            ) from exc
        if not isinstance(text, str) or not text.strip():
            raise AssessmentProviderError("Groq returned no assessment content.")
        return text


class GroqLLMProvider:
    """
    Groq free-tier general LLM provider (OpenAI-compatible), for the voice
    agent and other generate/generate_structured call sites.
    """

    name = "groq"

    def __init__(
        self,
        api_key: str,
        model: str = "llama-3.1-8b-instant",
        timeout: float = 20.0,
        max_retries: int = 2,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self.max_retries = max_retries
        self.transport = transport
        self.endpoint = "https://api.groq.com/openai/v1/chat/completions"

    async def _post(self, payload: dict) -> dict:
        last_error: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                async with httpx.AsyncClient(timeout=self.timeout, transport=self.transport) as client:
                    response = await client.post(
                        self.endpoint,
                        headers={
                            "Authorization": f"Bearer {self.api_key}",
                            "Content-Type": "application/json",
                        },
                        json=payload,
                    )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = exc
                if attempt < self.max_retries:
                    await asyncio.sleep(0.25 * (2**attempt))
                    continue
                raise AssessmentProviderError("Groq could not be reached or timed out.") from exc
            if response.status_code in {408, 429, 500, 502, 503, 504}:
                last_error = AssessmentProviderError(
                    f"Groq temporary error (HTTP {response.status_code})."
                )
                if attempt < self.max_retries:
                    await asyncio.sleep(0.25 * (2**attempt))
                    continue
                raise last_error
            if not response.is_success:
                raise AssessmentProviderError(
                    f"Groq rejected request (HTTP {response.status_code})."
                )
            try:
                body = response.json()
            except ValueError as exc:
                raise AssessmentProviderError("Groq returned invalid JSON.") from exc
            if not isinstance(body, dict):
                raise AssessmentProviderError("Groq returned an unexpected response.")
            return body
        raise AssessmentProviderError("Groq request failed.") from last_error

    async def generate(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
        temperature: float = 0.0,
    ) -> str:
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})
        body = await self._post(
            {"model": self.model, "messages": messages, "temperature": temperature}
        )
        try:
            content = body["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise AssessmentProviderError("Groq returned no message content.") from exc
        if not isinstance(content, str) or not content.strip():
            raise AssessmentProviderError("Groq returned empty message content.")
        return content

    async def generate_structured(
        self,
        prompt: str,
        schema_model: type[TModel],
        *,
        system_prompt: str | None = None,
    ) -> TModel:
        schema_json = json.dumps(schema_model.model_json_schema())
        full_system = (
            (system_prompt + "\n\n" if system_prompt else "")
            + f"Return only valid JSON conforming to this schema: {schema_json}"
        )
        body = await self._post(
            {
                "model": self.model,
                "messages": [
                    {"role": "system", "content": full_system},
                    {"role": "user", "content": prompt},
                ],
                "response_format": {"type": "json_object"},
                "temperature": 0.0,
            }
        )
        try:
            content = body["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise AssessmentProviderError("Groq returned no structured content.") from exc
        try:
            return schema_model.model_validate_json(content)
        except ValidationError as exc:
            raise AssessmentProviderError("Groq structured output failed schema validation.") from exc

    async def assess(self, complaint: dict) -> StructuredAssessment:
        return await self.generate_structured(
            json.dumps(complaint, ensure_ascii=False),
            StructuredAssessment,
            system_prompt=(
                "Assess the supplied complaint for completeness. Do not decide liability, "
                "eligibility, or an institutional outcome. Keep confidence conservative."
            ),
        )

    async def health_check(self) -> ProviderHealthStatus:
        started = time.monotonic()
        try:
            await self.generate("Reply with the single word: ready", temperature=0.0)
            elapsed_ms = int((time.monotonic() - started) * 1000)
            return ProviderHealthStatus(
                provider=self.name,
                healthy=True,
                detail=f"Groq reachable ({self.model})",
                latency_ms=elapsed_ms,
            )
        except AssessmentProviderError as exc:
            return ProviderHealthStatus(provider=self.name, healthy=False, detail=str(exc))


def get_assessment_provider(
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> AssessmentProvider:
    config = settings or get_settings()
    if not config.ai_external_processing_approved:
        return UnconfiguredAssessmentProvider(
            "External AI processing is disabled until it is explicitly approved."
        )

    provider = config.ai_provider.strip().lower()
    common = {
        "timeout": config.ai_request_timeout_seconds,
        "max_retries": config.ai_max_retries,
        "transport": transport,
    }
    if provider == "openai" and config.ai_api_key:
        return OpenAIAssessmentProvider(
            api_key=config.ai_api_key,
            model=config.ai_model or "gpt-4o-mini",
            **common,
        )
    if provider == "groq" and config.ai_api_key:
        return GroqAssessmentProvider(
            api_key=config.ai_api_key,
            model=config.ai_model or "llama-3.1-8b-instant",
            **common,
        )
    if provider in {"gemini", "google"} and config.gemini_api_key:
        return GeminiAssessmentProvider(
            api_key=config.gemini_api_key,
            model=config.gemini_model,
            **common,
        )
    if provider in {"openai", "gemini", "google"}:
        return UnconfiguredAssessmentProvider(
            f"The configured {provider} assessment provider has no API key."
        )
    if provider == "groq":
        return UnconfiguredAssessmentProvider(
            "The Groq assessment provider requires AI_API_KEY (free at console.groq.com)."
        )
    if provider == "ollama":
        return OllamaLLMProvider(
            base_url=config.ollama_base_url,
            model=config.ollama_chat_model,
            timeout=config.ai_request_timeout_seconds,
            max_retries=config.ai_max_retries,
            transport=transport,
        )
    return UnconfiguredAssessmentProvider(
        "Set AI_PROVIDER to ollama, openai, or gemini."
    )


class RerankCandidate(BaseModel):
    chunk_id: str
    content: str
    base_score: float = 0.0


class RerankResult(BaseModel):
    chunk_id: str
    score: float


class LLMProvider(Protocol):
    name: str

    async def generate(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
        temperature: float = 0.0,
    ) -> str: ...

    async def generate_structured(
        self,
        prompt: str,
        schema_model: type[TModel],
        *,
        system_prompt: str | None = None,
    ) -> TModel: ...

    async def health_check(self) -> ProviderHealthStatus: ...


class EmbeddingProvider(Protocol):
    name: str
    model_name: str
    dimensions: int

    async def embed_texts(self, texts: list[str]) -> list[list[float]]: ...

    async def health_check(self) -> ProviderHealthStatus: ...


class RerankProvider(Protocol):
    name: str

    async def rerank(
        self,
        query: str,
        candidates: list[RerankCandidate],
        top_k: int = 5,
    ) -> list[RerankResult]: ...


class UnconfiguredLLMProvider:
    name = "unconfigured"

    def __init__(self, reason: str = "No LLM provider is configured.") -> None:
        self.reason = reason

    async def generate(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
        temperature: float = 0.0,
    ) -> str:
        raise AssessmentProviderError(self.reason)

    async def generate_structured(
        self,
        prompt: str,
        schema_model: type[TModel],
        *,
        system_prompt: str | None = None,
    ) -> TModel:
        raise AssessmentProviderError(self.reason)

    async def health_check(self) -> ProviderHealthStatus:
        return ProviderHealthStatus(provider=self.name, healthy=False, detail=self.reason)


class OllamaLLMProvider:
    name = "ollama"

    def __init__(
        self,
        base_url: str = "http://localhost:11434",
        model: str = "llama3.1",
        timeout: float = 20.0,
        max_retries: int = 2,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout
        self.max_retries = max_retries
        self.transport = transport

    async def _post(self, path: str, payload: dict) -> dict:
        last_error: Exception | None = None
        url = f"{self.base_url}{path}"
        for attempt in range(self.max_retries + 1):
            try:
                async with httpx.AsyncClient(timeout=self.timeout, transport=self.transport) as client:
                    response = await client.post(url, json=payload)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = exc
                if attempt < self.max_retries:
                    await asyncio.sleep(0.25 * (2**attempt))
                    continue
                raise AssessmentProviderError("Ollama could not be reached or timed out.") from exc

            if response.status_code in {408, 429, 500, 502, 503, 504}:
                last_error = AssessmentProviderError(f"Ollama temporary error (HTTP {response.status_code}).")
                if attempt < self.max_retries:
                    await asyncio.sleep(0.25 * (2**attempt))
                    continue
                raise last_error
            if not response.is_success:
                raise AssessmentProviderError(f"Ollama rejected request (HTTP {response.status_code}).")
            try:
                body = response.json()
            except ValueError as exc:
                raise AssessmentProviderError("Ollama returned invalid JSON.") from exc
            if not isinstance(body, dict):
                raise AssessmentProviderError("Ollama returned an unexpected response.")
            return body
        raise AssessmentProviderError("Ollama request failed.") from last_error

    async def generate(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
        temperature: float = 0.0,
    ) -> str:
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})
        body = await self._post(
            "/api/chat",
            {
                "model": self.model,
                "messages": messages,
                "stream": False,
                "options": {"temperature": temperature},
            },
        )
        content = body.get("message", {}).get("content")
        if not isinstance(content, str) or not content.strip():
            raise AssessmentProviderError("Ollama returned empty message content.")
        return content

    async def generate_structured(
        self,
        prompt: str,
        schema_model: type[TModel],
        *,
        system_prompt: str | None = None,
    ) -> TModel:
        schema_json = json.dumps(schema_model.model_json_schema())
        full_system = (
            (system_prompt + "\n\n" if system_prompt else "")
            + f"Return only valid JSON conforming to this schema: {schema_json}"
        )
        messages = [
            {"role": "system", "content": full_system},
            {"role": "user", "content": prompt},
        ]
        body = await self._post(
            "/api/chat",
            {
                "model": self.model,
                "messages": messages,
                "stream": False,
                "format": "json",
                "options": {"temperature": 0.0},
            },
        )
        content = body.get("message", {}).get("content")
        if not isinstance(content, str) or not content.strip():
            raise AssessmentProviderError("Ollama returned empty structured output.")
        try:
            return schema_model.model_validate_json(content)
        except ValidationError as exc:
            raise AssessmentProviderError("Ollama structured output failed schema validation.") from exc

    async def assess(self, complaint: dict) -> StructuredAssessment:
        return await self.generate_structured(
            json.dumps(complaint, ensure_ascii=False),
            StructuredAssessment,
            system_prompt=(
                "Assess the supplied complaint for completeness. Do not decide liability, "
                "eligibility, or an institutional outcome. Keep confidence conservative."
            ),
        )

    async def health_check(self) -> ProviderHealthStatus:
        started = time.monotonic()
        try:
            async with httpx.AsyncClient(timeout=self.timeout, transport=self.transport) as client:
                response = await client.get(f"{self.base_url}/api/tags")
            elapsed_ms = int((time.monotonic() - started) * 1000)
            if response.is_success:
                return ProviderHealthStatus(
                    provider=self.name,
                    healthy=True,
                    detail=f"Ollama reachable ({self.model})",
                    latency_ms=elapsed_ms,
                )
            return ProviderHealthStatus(
                provider=self.name,
                healthy=False,
                detail=f"Ollama returned HTTP {response.status_code}",
                latency_ms=elapsed_ms,
            )
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            return ProviderHealthStatus(provider=self.name, healthy=False, detail=str(exc))


class OllamaEmbeddingProvider:
    name = "ollama"

    def __init__(
        self,
        base_url: str = "http://localhost:11434",
        model_name: str = "nomic-embed-text",
        dimensions: int = 384,
        timeout: float = 20.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model_name = model_name
        self.dimensions = dimensions
        self.timeout = timeout
        self.transport = transport

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        try:
            async with httpx.AsyncClient(timeout=self.timeout, transport=self.transport) as client:
                response = await client.post(
                    f"{self.base_url}/api/embed",
                    json={"model": self.model_name, "input": texts},
                )
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise AssessmentProviderError("Ollama embedding service unreachable.") from exc
        if not response.is_success:
            raise AssessmentProviderError(f"Ollama embedding failed (HTTP {response.status_code}).")
        body = response.json()
        embeddings = body.get("embeddings")
        if not isinstance(embeddings, list) or len(embeddings) != len(texts):
            raise AssessmentProviderError("Ollama returned invalid embeddings payload.")
        normalized: list[list[float]] = []
        for vec in embeddings:
            if len(vec) < self.dimensions:
                raise AssessmentProviderError(
                    f"Embedding dimension {len(vec)} is smaller than configured {self.dimensions}."
                )
            sliced = [float(v) for v in vec[: self.dimensions]]
            norm = math.sqrt(sum(v * v for v in sliced)) or 1.0
            normalized.append([v / norm for v in sliced])
        return normalized

    async def health_check(self) -> ProviderHealthStatus:
        started = time.monotonic()
        try:
            async with httpx.AsyncClient(timeout=self.timeout, transport=self.transport) as client:
                response = await client.get(f"{self.base_url}/api/tags")
            elapsed_ms = int((time.monotonic() - started) * 1000)
            return ProviderHealthStatus(
                provider=self.name,
                healthy=response.is_success,
                detail=f"Ollama embeddings ({self.model_name})",
                latency_ms=elapsed_ms,
            )
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            return ProviderHealthStatus(provider=self.name, healthy=False, detail=str(exc))


class UnconfiguredEmbeddingProvider:
    name = "unconfigured"
    model_name = "unconfigured"

    def __init__(self, dimensions: int = 384, reason: str = "No embedding provider is configured.") -> None:
        self.dimensions = dimensions
        self.reason = reason

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        raise AssessmentProviderError(self.reason)

    async def health_check(self) -> ProviderHealthStatus:
        return ProviderHealthStatus(provider=self.name, healthy=False, detail=self.reason)


class FastEmbedEmbeddingProvider:
    """Local ONNX multilingual semantic embedding provider (no external API)."""

    name = "fastembed"

    def __init__(
        self,
        model_name: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
        dimensions: int = 384,
    ) -> None:
        self.model_name = model_name
        self.dimensions = dimensions
        self._model = None

    def _get_model(self):
        if self._model is None:
            from fastembed import TextEmbedding

            self._model = TextEmbedding(model_name=self.model_name)
        return self._model

    def _embed_sync(self, texts: list[str], *, prefix: str = "") -> list[list[float]]:
        model = self._get_model()
        use_e5_prefix = "e5" in self.model_name.lower()
        prepared = [f"{prefix}{t}" for t in texts] if (use_e5_prefix and prefix) else texts
        vectors = list(model.embed(prepared))
        result: list[list[float]] = []
        for vec in vectors:
            arr = [float(v) for v in vec.tolist()]
            if len(arr) != self.dimensions:
                raise AssessmentProviderError(
                    f"FastEmbed model {self.model_name} produced {len(arr)} dims, expected {self.dimensions}."
                )
            norm = math.sqrt(sum(v * v for v in arr)) or 1.0
            result.append([v / norm for v in arr])
        return result

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        return await asyncio.to_thread(self._embed_sync, texts, prefix="passage: ")

    async def embed_query(self, query: str) -> list[float]:
        [vec] = await asyncio.to_thread(self._embed_sync, [query], prefix="query: ")
        return vec

    async def health_check(self) -> ProviderHealthStatus:
        started = time.monotonic()
        try:
            await self.embed_query("health check")
            elapsed_ms = int((time.monotonic() - started) * 1000)
            return ProviderHealthStatus(
                provider=self.name,
                healthy=True,
                detail=f"FastEmbed ready ({self.model_name})",
                latency_ms=elapsed_ms,
            )
        except Exception as exc:
            return ProviderHealthStatus(provider=self.name, healthy=False, detail=str(exc))


class LocalHashEmbeddingProvider:
    """Zero-dependency deterministic n-gram hashing embedder for offline tests and fallback."""

    name = "local_hash"
    model_name = "trigram-hash-v1"

    def __init__(self, dimensions: int = 384) -> None:
        self.dimensions = dimensions

    def _embed_one(self, text: str) -> list[float]:
        vec = [0.0] * self.dimensions
        cleaned = re.sub(r"\s+", " ", text.lower()).strip()
        tokens = re.findall(r"[a-z0-9]+", cleaned)
        features = list(tokens)
        for token in tokens:
            if len(token) >= 3:
                features.extend(token[i : i + 3] for i in range(len(token) - 2))
        for feat in features:
            digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
            idx = int.from_bytes(digest[:4], "little") % self.dimensions
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            vec[idx] += sign
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        return [self._embed_one(text) for text in texts]

    async def health_check(self) -> ProviderHealthStatus:
        return ProviderHealthStatus(provider=self.name, healthy=True, detail="Local deterministic embedder ready", latency_ms=0)


class NoopRerankProvider:
    name = "none"

    async def rerank(
        self,
        query: str,
        candidates: list[RerankCandidate],
        top_k: int = 5,
    ) -> list[RerankResult]:
        return [
            RerankResult(chunk_id=c.chunk_id, score=c.base_score)
            for c in candidates[:top_k]
        ]


class LexicalOverlapRerankProvider:
    name = "lexical_overlap"

    async def rerank(
        self,
        query: str,
        candidates: list[RerankCandidate],
        top_k: int = 5,
    ) -> list[RerankResult]:
        query_terms = set(re.findall(r"[a-z0-9]+", query.lower()))
        scored: list[RerankResult] = []
        for c in candidates:
            doc_terms = set(re.findall(r"[a-z0-9]+", c.content.lower()))
            overlap = len(query_terms & doc_terms) / max(len(query_terms), 1)
            scored.append(RerankResult(chunk_id=c.chunk_id, score=c.base_score + 0.25 * overlap))
        scored.sort(key=lambda item: item.score, reverse=True)
        return scored[:top_k]


def get_llm_provider(
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> LLMProvider:
    config = settings or get_settings()
    provider = config.ai_provider.strip().lower()
    if provider == "ollama":
        return OllamaLLMProvider(
            base_url=config.ollama_base_url,
            model=config.ollama_chat_model,
            timeout=config.ai_request_timeout_seconds,
            max_retries=config.ai_max_retries,
            transport=transport,
        )
    if provider == "groq" and config.ai_api_key:
        return GroqLLMProvider(
            api_key=config.ai_api_key,
            model=config.ai_model or "llama-3.1-8b-instant",
            timeout=config.ai_request_timeout_seconds,
            max_retries=config.ai_max_retries,
            transport=transport,
        )
    if provider == "groq":
        return UnconfiguredLLMProvider(
            "The Groq LLM provider requires AI_API_KEY (free at console.groq.com)."
        )
    return UnconfiguredLLMProvider("Set AI_PROVIDER=ollama or groq for LLM inference.")


def get_embedding_provider(
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> EmbeddingProvider:
    config = settings or get_settings()
    provider = config.ai_embedding_provider.strip().lower()
    is_prod = config.app_env.strip().lower() in {"prod", "production"}
    if provider == "ollama":
        return OllamaEmbeddingProvider(
            base_url=config.ollama_base_url,
            model_name=config.ollama_embed_model,
            dimensions=config.ai_embedding_dimensions,
            timeout=config.ai_request_timeout_seconds,
            transport=transport,
        )
    if provider == "fastembed":
        return FastEmbedEmbeddingProvider(
            model_name=config.fastembed_model,
            dimensions=config.ai_embedding_dimensions,
        )
    if provider == "local_hash":
        if is_prod:
            raise AssessmentProviderError("Hash embeddings are not permitted in production.")
        if config.app_env.strip().lower() not in {"test", "testing"}:
            raise AssessmentProviderError("Hash embeddings are permitted only in tests.")
        return LocalHashEmbeddingProvider(dimensions=config.ai_embedding_dimensions)
    return UnconfiguredEmbeddingProvider(
        dimensions=config.ai_embedding_dimensions,
        reason="Set AI_EMBEDDING_PROVIDER to fastembed or ollama.",
    )


def get_rerank_provider(settings: Settings | None = None) -> RerankProvider:
    config = settings or get_settings()
    if config.ai_rerank_provider.strip().lower() == "lexical":
        return LexicalOverlapRerankProvider()
    return NoopRerankProvider()
