from __future__ import annotations

from enum import Enum
from uuid import UUID

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class AnalysisType(str, Enum):
    SUMMARY = "summary"
    CHRONOLOGY = "chronology"
    COMPARISON = "comparison"
    INCONSISTENCIES = "inconsistencies"
    INFORMATION_GAPS = "information_gaps"


class EvidenceCitation(BaseModel):
    document_id: UUID
    document_version: int = Field(ge=1)
    page_number: int | None = Field(default=None, ge=1)
    quote: str = Field(min_length=5, max_length=600)
    char_start: int = Field(ge=0)
    char_end: int = Field(gt=0)
    source_type: Literal["document_text", "document_metadata"] = "document_text"


class AnalysisFinding(BaseModel):
    finding_type: str = Field(min_length=1, max_length=60)
    statement: str = Field(min_length=1, max_length=2000)
    supporting_evidence: list[EvidenceCitation] = Field(default_factory=list)
    contradicting_evidence: list[EvidenceCitation] = Field(default_factory=list)
    uncertainty: float = Field(ge=0, le=1, default=0.5)

    @model_validator(mode="after")
    def require_citations(self) -> "AnalysisFinding":
        if not self.supporting_evidence and not self.contradicting_evidence:
            raise ValueError("Every finding must include supporting or contradicting evidence citations.")
        return self


class CaseAnalysisResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    analysis_id: UUID
    case_id: UUID
    analysis_type: AnalysisType
    findings: list[AnalysisFinding] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    uncertainty: float = Field(ge=0, le=1)
    human_review_required: Literal[True] = True


class AnalysisRequest(BaseModel):
    identity_id: UUID
    analysis_type: AnalysisType


class CaseAIAnalysisResponse(CaseAnalysisResult):
    pass


class RetrievedChunkResponse(BaseModel):
    chunk_id: UUID
    corpus_type: Literal["institutional", "case_evidence"]
    document_id: UUID
    document_version: int
    title_or_filename: str
    page_number: int | None = None
    paragraph_index: int | None = None
    char_start: int = Field(ge=0)
    char_end: int = Field(ge=0)
    content: str
    score: float
    citation_code: str | None = None
    case_id: UUID | None = None
    complaint_id: UUID | None = None


class RagSearchResponse(BaseModel):
    query: str
    case_id: UUID
    results: list[RetrievedChunkResponse] = Field(default_factory=list)
    verified: Literal[False] = False
    generated_at: str
