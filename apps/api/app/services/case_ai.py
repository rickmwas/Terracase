from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from typing import Iterable
from uuid import UUID

from pydantic import ValidationError

from app.schemas.case_ai import (
    AnalysisFinding,
    AnalysisType,
    CaseAnalysisResult,
    EvidenceCitation,
)


@dataclass(frozen=True)
class CaseDocumentEvidence:
    id: UUID
    file_name: str
    version: int
    extracted_text: str | None
    extraction_status: str

    @property
    def metadata_quote(self) -> str:
        return f"extraction_status={self.extraction_status}; content_available={bool(self.extracted_text)}"


_DATE = re.compile(r"\b(?:\d{4}-\d{2}-\d{2}|\d{1,2}[/-]\d{1,2}[/-]\d{2,4})\b")
_AMOUNT = re.compile(
    r"(?<![\w/-])(?:(?:KES|KSh|USD|EUR|GBP)\s*)?\d{1,3}(?:,\d{3})+(?:\.\d{2})?(?![\w/-])",
    re.IGNORECASE,
)


def _citation(document: CaseDocumentEvidence, start: int, end: int, quote: str, *, metadata: bool = False):
    return EvidenceCitation(
        document_id=document.id,
        document_version=document.version,
        quote=quote,
        char_start=start,
        char_end=end,
        source_type="document_metadata" if metadata else "document_text",
    )


def _context(text: str, start: int, end: int, padding: int = 70) -> tuple[int, int, str]:
    quote_start = max(0, start - padding)
    quote_end = min(len(text), max(end + padding, start + 5))
    raw = text[quote_start:quote_end]
    leading = len(raw) - len(raw.lstrip())
    trailing = len(raw) - len(raw.rstrip())
    quote_start += leading
    quote_end -= trailing
    return quote_start, quote_end, text[quote_start:quote_end]


def _literal_values(document: CaseDocumentEvidence, pattern: re.Pattern) -> dict[str, EvidenceCitation]:
    result: dict[str, EvidenceCitation] = {}
    text = document.extracted_text or ""
    for match in pattern.finditer(text):
        value = match.group(0).strip()
        if value not in result:
            start, end, quote = _context(text, match.start(), match.end())
            if len(quote) >= 5:
                result[value] = _citation(document, start, end, quote)
    return result


def _cross_document_findings(
    documents: list[CaseDocumentEvidence], *, mismatches_only: bool
) -> list[AnalysisFinding]:
    findings: list[AnalysisFinding] = []
    for pattern_name, pattern in (("date", _DATE), ("amount", _AMOUNT)):
        per_document = [(doc, _literal_values(doc, pattern)) for doc in documents if doc.extracted_text]
        for index, (left_doc, left_values) in enumerate(per_document):
            for right_doc, right_values in per_document[index + 1 :]:
                shared = sorted(set(left_values) & set(right_values))
                differing = sorted(set(left_values) ^ set(right_values))
                if mismatches_only:
                    if not shared and len(set(left_values) | set(right_values)) > 1:
                        left_value = next(iter(left_values.items()), None)
                        right_value = next(iter(right_values.items()), None)
                        if left_value and right_value and left_value[0] != right_value[0]:
                            findings.append(
                                AnalysisFinding(
                                    finding_type="potential_inconsistency",
                                    statement=(
                                        f"Potentially different {pattern_name} values appear in "
                                        f"{left_doc.file_name} ({left_value[0]}) and "
                                        f"{right_doc.file_name} ({right_value[0]})."
                                    ),
                                    supporting_evidence=[left_value[1], right_value[1]],
                                    uncertainty=0.65,
                                )
                            )
                else:
                    for value in shared:
                        findings.append(
                            AnalysisFinding(
                                finding_type="cross_document_match",
                                statement=(
                                    f"Both {left_doc.file_name} and {right_doc.file_name} contain "
                                    f"the exact {pattern_name} value {value}."
                                ),
                                supporting_evidence=[left_values[value], right_values[value]],
                                uncertainty=0.2,
                            )
                        )
                    if not shared and differing:
                        findings.append(
                            AnalysisFinding(
                                finding_type="cross_document_difference",
                                statement=(
                                    f"The compared documents contain different literal {pattern_name} "
                                    "values; this does not establish a factual contradiction."
                                ),
                                supporting_evidence=[
                                    *list(left_values.values())[:1],
                                    *list(right_values.values())[:1],
                                ],
                                uncertainty=0.75,
                            )
                        )
    return findings


def build_case_analysis(
    case_id: UUID,
    documents: Iterable[CaseDocumentEvidence],
    analysis_type: AnalysisType,
    *,
    analysis_id: UUID | None = None,
) -> CaseAnalysisResult:
    docs = list(documents)
    findings: list[AnalysisFinding] = []
    limitations = [
        "This deterministic synthesis is not legal advice or a factual finding.",
        "Only current case-linked documents and their extracted text were considered.",
    ]

    if analysis_type == AnalysisType.SUMMARY:
        for document in docs:
            raw_text = document.extracted_text or ""
            leading = len(raw_text) - len(raw_text.lstrip())
            text = raw_text.strip()
            if not text:
                continue
            snippet = text[:600].strip()
            if len(snippet) < 5:
                continue
            findings.append(
                AnalysisFinding(
                    finding_type="document_summary",
                    statement=f"{document.file_name} begins with: {snippet[:450]}",
                    supporting_evidence=[_citation(document, leading, leading + len(snippet), snippet)],
                    uncertainty=0.35,
                )
            )
        limitations.append("Summaries quote extracted text and do not infer missing context.")
    elif analysis_type == AnalysisType.CHRONOLOGY:
        dated: list[tuple[str, AnalysisFinding]] = []
        for document in docs:
            text = document.extracted_text or ""
            for match in _DATE.finditer(text):
                start, end, quote = _context(text, match.start(), match.end())
                dated.append(
                    (
                        match.group(0),
                        AnalysisFinding(
                            finding_type="dated_reference",
                            statement=f"Date reference {match.group(0)} appears in {document.file_name}.",
                            supporting_evidence=[_citation(document, start, end, quote)],
                            uncertainty=0.4,
                        ),
                    )
                )
        findings = [item[1] for item in sorted(dated, key=lambda item: item[0])]
        limitations.append("Chronology is sorted by the displayed date string; ambiguous dates are not normalized.")
    elif analysis_type == AnalysisType.COMPARISON:
        findings = _cross_document_findings(docs, mismatches_only=False)
        limitations.append("Comparison detects literal date and amount matches/differences only.")
    elif analysis_type == AnalysisType.INCONSISTENCIES:
        findings = _cross_document_findings(docs, mismatches_only=True)
        limitations.append("Potential inconsistencies are heuristic and require verification against source documents.")
    elif analysis_type == AnalysisType.INFORMATION_GAPS:
        for document in docs:
            if not (document.extracted_text or "").strip():
                quote = document.metadata_quote
                findings.append(
                    AnalysisFinding(
                        finding_type="extraction_gap",
                        statement=f"No extracted content is available for {document.file_name}.",
                        supporting_evidence=[_citation(document, 0, len(quote), quote, metadata=True)],
                        uncertainty=0.2,
                    )
                )
        if not findings:
            limitations.append(
                "No extraction gaps were detected; this does not establish that the case file is complete."
            )

    if not docs:
        limitations.append("No current case-linked documents were available for analysis.")
    elif not findings:
        limitations.append("No findings met the selected deterministic analysis rule.")

    uncertainty = 0.85 if not docs else (0.65 if not findings else max(f.uncertainty for f in findings))
    result = CaseAnalysisResult(
        analysis_id=analysis_id or uuid.uuid4(),
        case_id=case_id,
        analysis_type=analysis_type,
        findings=findings,
        limitations=limitations,
        uncertainty=uncertainty,
        human_review_required=True,
    )
    validate_analysis_citations(result, docs)
    return result


def validate_analysis_citations(
    result: CaseAnalysisResult, documents: Iterable[CaseDocumentEvidence]
) -> None:
    """Reject uncited findings and citations not verbatim in the analyzed case evidence."""
    by_id = {document.id: document for document in documents}
    for index, finding in enumerate(result.findings):
        citations = [*finding.supporting_evidence, *finding.contradicting_evidence]
        if not citations:
            raise ValueError(f"Finding {index} has no supporting or contradicting citations.")
        for citation in citations:
            source = by_id.get(citation.document_id)
            if source is None or citation.document_version != source.version:
                raise ValueError(f"Finding {index} cites a document outside the analyzed case evidence.")
            if citation.source_type == "document_metadata":
                text = source.metadata_quote
            else:
                text = source.extracted_text or ""
            if (
                citation.char_end > len(text)
                or citation.char_start >= citation.char_end
                or text[citation.char_start : citation.char_end].strip() != citation.quote
                or citation.quote not in text
            ):
                raise ValueError(f"Finding {index} contains a citation that is not verbatim source evidence.")


def parse_case_analysis_result(value: dict) -> CaseAnalysisResult:
    try:
        result = CaseAnalysisResult.model_validate(value)
    except ValidationError as exc:
        raise ValueError("Stored case analysis failed schema validation.") from exc
    if result.human_review_required is not True:
        raise ValueError("Human review is mandatory for case analysis.")
    return result
