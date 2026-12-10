from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.api.routes.case_ai import load_case_evidence
from app.models.base import RoleName
from app.models.models import Case, CaseStatus, Complaint, ComplaintStatus, Document, Role, User
from app.schemas.case_ai import (
    AnalysisFinding,
    AnalysisType,
    CaseAnalysisResult,
)
from app.services.case_ai import (
    CaseDocumentEvidence,
    build_case_analysis,
    validate_analysis_citations,
)
from app.services.control_plane import (
    TOOL_CATALOG,
    can_execute,
    execution_is_approved,
    idempotency_payload_matches,
    validate_tool_input,
)


@pytest.fixture
def case_documents():
    return [
        CaseDocumentEvidence(
            id=uuid4(),
            file_name="complaint.txt",
            version=1,
            extracted_text="Incident occurred on 2025-01-02; reported KES 10,000.",
            extraction_status="complete",
        ),
        CaseDocumentEvidence(
            id=uuid4(),
            file_name="response.txt",
            version=2,
            extracted_text="Incident occurred on 2025-01-02; reported KES 15,000.",
            extraction_status="complete",
        ),
    ]


@pytest.mark.parametrize(
    "analysis_type",
    [
        AnalysisType.SUMMARY,
        AnalysisType.CHRONOLOGY,
        AnalysisType.COMPARISON,
        AnalysisType.INCONSISTENCIES,
        AnalysisType.INFORMATION_GAPS,
    ],
)
def test_case_analysis_results_are_case_scoped_reviewable_and_cited(case_documents, analysis_type):
    case_id = uuid4()
    result = build_case_analysis(case_id, case_documents, analysis_type)

    assert result.case_id == case_id
    assert result.analysis_id
    assert result.analysis_type == analysis_type
    assert result.human_review_required is True
    assert 0 <= result.uncertainty <= 1
    for finding in result.findings:
        citations = finding.supporting_evidence + finding.contradicting_evidence
        assert citations
        assert all(citation.document_id in {doc.id for doc in case_documents} for citation in citations)
    validate_analysis_citations(result, case_documents)


def test_comparison_and_inconsistency_identify_potential_amount_mismatch(case_documents):
    comparison = build_case_analysis(uuid4(), case_documents, AnalysisType.COMPARISON)
    inconsistencies = build_case_analysis(uuid4(), case_documents, AnalysisType.INCONSISTENCIES)

    assert any("different literal amount values" in item.statement for item in comparison.findings)
    assert any(item.finding_type == "potential_inconsistency" for item in inconsistencies.findings)


def test_information_gap_is_cited_to_extraction_metadata():
    document = CaseDocumentEvidence(
        id=uuid4(),
        file_name="unprocessed.pdf",
        version=1,
        extracted_text=None,
        extraction_status="pending",
    )
    result = build_case_analysis(uuid4(), [document], AnalysisType.INFORMATION_GAPS)

    citation = result.findings[0].supporting_evidence[0]
    assert citation.source_type == "document_metadata"
    assert citation.quote == "extraction_status=pending; content_available=False"


def test_analysis_with_no_documents_returns_a_limited_empty_result():
    result = build_case_analysis(uuid4(), [], AnalysisType.SUMMARY)

    assert result.findings == []
    assert result.uncertainty > 0.8
    assert any("No current case-linked documents" in item for item in result.limitations)
    assert result.human_review_required is True


def test_uncited_analysis_finding_is_rejected():
    with pytest.raises(ValidationError, match="must include supporting or contradicting"):
        AnalysisFinding(finding_type="claim", statement="Unsupported claim")

    with pytest.raises(ValidationError, match="must include supporting or contradicting"):
        CaseAnalysisResult(
            analysis_id=uuid4(),
            case_id=uuid4(),
            analysis_type=AnalysisType.SUMMARY,
            findings=[{"finding_type": "claim", "statement": "Unsupported claim"}],
            limitations=[],
            uncertainty=0.5,
            human_review_required=True,
        )


def test_citation_must_be_verbatim_and_case_scoped(case_documents):
    result = build_case_analysis(uuid4(), case_documents[:1], AnalysisType.SUMMARY)
    invalid = result.findings[0].model_copy(
        update={
            "supporting_evidence": [
                result.findings[0].supporting_evidence[0].model_copy(update={"quote": "fabricated text"})
            ]
        }
    )
    result.findings = [invalid]
    with pytest.raises(ValueError, match="not verbatim"):
        validate_analysis_citations(result, case_documents[:1])


def test_control_plane_contracts_validate_typed_payloads_and_levels():
    contract, payload = validate_tool_input("case.ai.analyze", {"analysis_type": "summary"})

    assert contract.action_level.value == "L1"
    assert payload == {"analysis_type": "summary"}
    assert contract.public_dict()["input_schema"]["properties"]["analysis_type"]
    with pytest.raises(ValueError, match="Invalid input"):
        validate_tool_input("case.note.create", {"body": ""})
    with pytest.raises(ValueError, match="Unknown control-plane tool"):
        validate_tool_input("not.registered", {})


def test_control_plane_approval_kill_switch_and_idempotency_rules():
    l1 = TOOL_CATALOG["case.ai.analyze"]
    l2 = TOOL_CATALOG["case.note.create"]
    l3 = TOOL_CATALOG["case.status.change"]

    assert execution_is_approved(l1, [])
    assert not execution_is_approved(l2, [])
    assert execution_is_approved(l2, ["approved"])
    assert not execution_is_approved(l3, ["approved"])
    assert execution_is_approved(l3, ["approved", "approved"])
    assert can_execute(l1, enabled=True, approvals=[])[0]
    assert not can_execute(l1, enabled=False, approvals=[])[0]
    assert not can_execute(l3, enabled=True, approvals=["approved", "approved"])[0]

    proposal = type(
        "Proposal",
        (),
        {
            "case_id": "case",
            "tool_name": "case.ai.analyze",
            "payload": {"analysis_type": "summary"},
        },
    )()
    assert idempotency_payload_matches(
        proposal,
        case_id="case",
        tool_name="case.ai.analyze",
        payload={"analysis_type": "summary"},
    )
    assert not idempotency_payload_matches(
        proposal,
        case_id="case",
        tool_name="case.ai.analyze",
        payload={"analysis_type": "chronology"},
    )


@pytest.mark.asyncio
async def test_case_ai_loads_only_clean_completed_and_indexed_current_documents(db_session):
    role = Role(name=RoleName.COMPLAINANT, description="Complainant")
    user = User(
        email="case-ai-ingestion@test.local",
        full_name="Synthetic Complainant",
        password_hash="unused",
        role=role,
    )
    db_session.add_all([role, user])
    await db_session.flush()
    complaint = Complaint(
        reference="ACC-AI-INGEST-1",
        title="Synthetic complaint",
        description="Synthetic complaint for AI ingestion filtering.",
        category="service",
        status=ComplaintStatus.SUBMITTED,
        complainant_id=user.id,
    )
    db_session.add(complaint)
    await db_session.flush()
    case = Case(
        reference="CASE-AI-INGEST-1",
        complaint_id=complaint.id,
        status=CaseStatus.OPEN,
    )
    db_session.add(case)
    await db_session.flush()

    ready = Document(
        case_id=case.id,
        complaint_id=complaint.id,
        file_name="ready.txt",
        storage_key="synthetic/ready.txt",
        content_type="text/plain",
        file_size=20,
        category="Evidence",
        malware_scan_status="clean",
        processing_status="completed",
        extraction_status="completed",
        retrieval_status="indexed",
        extracted_text="Synthetic indexed content.",
    )
    blocked = Document(
        case_id=case.id,
        complaint_id=complaint.id,
        file_name="unscanned.txt",
        storage_key="synthetic/unscanned.txt",
        content_type="text/plain",
        file_size=21,
        category="Evidence",
        malware_scan_status="pending",
        processing_status="completed",
        extraction_status="completed",
        retrieval_status="indexed",
        extracted_text="Must not enter case AI.",
    )
    db_session.add_all([ready, blocked])
    await db_session.flush()

    evidence = await load_case_evidence(db_session, case)

    assert [item.file_name for item in evidence] == ["ready.txt"]
