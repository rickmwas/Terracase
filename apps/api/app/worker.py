from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID

import pyttsx3
from sqlalchemy import or_, select, update

from app.core.config import get_settings
from app.core.database import SessionFactory, engine
from app.models.models import (
    AudioBriefing,
    BackgroundJob,
    CaseBriefing,
    Document,
    DocumentChunk,
    DocumentProcessingJob,
    InstitutionalDocument,
    Notification,
    User,
)
from app.services.email import EmailDeliveryError, get_email_provider
from app.services.documents import extract_document_with_provenance, extract_bytes_with_provenance
from app.services.rag import index_case_document, index_institutional_document
from app.services.storage import get_document_storage

logger = logging.getLogger("terracase.worker")
settings = get_settings()
storage = get_document_storage()
MAX_JOB_ATTEMPTS = 3
RETRY_BASE_DELAY_SECONDS = 1


class DocumentScanBlockedError(RuntimeError):
    pass


async def process_next_job() -> bool:
    async with SessionFactory() as db:
        async with db.begin():
            job = await db.scalar(
                select(BackgroundJob)
                .where(BackgroundJob.status == "queued")
                .where(
                    or_(
                        BackgroundJob.next_attempt_at.is_(None),
                        BackgroundJob.next_attempt_at <= datetime.now(timezone.utc),
                    )
                )
                .order_by(BackgroundJob.created_at, BackgroundJob.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if not job:
                return False
            job.status = "processing"
            job.attempts += 1
            job_id = job.id
            task_type = job.task_type
            entity_id = job.entity_id
            attempt = job.attempts
            job.next_attempt_at = None

    try:
        if task_type == "document_extract":
            await process_document(UUID(entity_id))
        elif task_type == "tts_briefing":
            await process_audio_briefing(UUID(entity_id))
        elif task_type == "email_notification":
            await process_email_notification(UUID(entity_id))
        elif task_type == "institutional_ingest":
            await process_institutional_document(UUID(entity_id))
        elif task_type == "voice_reminder":
            await process_voice_reminder(UUID(entity_id))
        else:
            raise ValueError(f"Unsupported background task type: {task_type}")
    except Exception as exc:
        logger.exception("Background job %s (%s) failed", job_id, task_type)
        retry = attempt < MAX_JOB_ATTEMPTS and not isinstance(exc, DocumentScanBlockedError)
        retry_at = (
            datetime.now(timezone.utc)
            + timedelta(seconds=min(RETRY_BASE_DELAY_SECONDS * (2 ** (attempt - 1)), 30))
            if retry
            else None
        )
        async with SessionFactory() as db:
            async with db.begin():
                job = await db.get(BackgroundJob, job_id)
                if job:
                    job.status = "queued" if retry else "failed"
                    job.error_message = str(exc)[:500]
                    job.next_attempt_at = retry_at
                if task_type == "document_extract":
                    document_uuid = _parse_uuid(entity_id)
                    processing_job = await db.scalar(
                        select(DocumentProcessingJob).where(
                            DocumentProcessingJob.idempotency_key == f"document:{entity_id}:extract"
                        )
                    )
                    document = (
                        await db.get(Document, document_uuid)
                        if document_uuid
                        else None
                    )
                    if processing_job:
                        processing_job.status = "queued" if retry else "failed"
                        processing_job.error_message = str(exc)[:500]
                    if document:
                        document.processing_status = "queued" if retry else "failed"
                        document.extraction_status = "queued" if retry else "failed"
                elif task_type == "tts_briefing":
                    briefing_uuid = _parse_uuid(entity_id)
                    audio = (
                        await db.scalar(
                            select(AudioBriefing).where(
                                AudioBriefing.briefing_id == briefing_uuid
                            )
                        )
                        if briefing_uuid
                        else None
                    )
                    if audio:
                        audio.status = "queued" if retry else "failed"
                        audio.error_message = str(exc)[:500]
                elif task_type == "email_notification":
                    notification_uuid = _parse_uuid(entity_id)
                    notification = (
                        await db.get(Notification, notification_uuid)
                        if notification_uuid
                        else None
                    )
                    if notification:
                        notification.delivery_status = "pending" if retry else "failed"
                        notification.last_error = str(exc)[:500]
                elif task_type == "institutional_ingest":
                    doc_uuid = _parse_uuid(entity_id)
                    if doc_uuid:
                        inst_doc = await db.get(InstitutionalDocument, doc_uuid)
                        if inst_doc:
                            inst_doc.retrieval_status = "queued" if retry else "failed"
        return True

    async with SessionFactory() as db:
        async with db.begin():
            job = await db.get(BackgroundJob, job_id)
            if job:
                job.status = "completed"
                job.error_message = None
    return True


async def process_document(document_id: UUID) -> None:
    blocked_status = None
    async with SessionFactory() as db:
        async with db.begin():
            document = await db.get(Document, document_id)
            if not document:
                raise ValueError(f"Document {document_id} no longer exists")
            if document.malware_scan_status != "clean":
                blocked_status = document.malware_scan_status
                await _mark_document_scan_blocked(db, document, blocked_status)
            else:
                document.processing_status = "processing"
                document.extraction_status = "processing"
                document.retrieval_status = "pending"
                await db.execute(
                    update(DocumentChunk)
                    .where(DocumentChunk.document_id == document.id)
                    .values(is_active=False)
                )
                processing_job = await db.scalar(
                    select(DocumentProcessingJob).where(
                        DocumentProcessingJob.idempotency_key == f"document:{document_id}:extract"
                    )
                )
                if processing_job:
                    processing_job.status = "processing"
                storage_key = document.storage_key
                content_type = document.content_type

    if blocked_status is not None:
        raise DocumentScanBlockedError(
            "Document processing requires a clean malware scan; indexing was blocked."
        )

    extracted = await asyncio.to_thread(
        extract_document_with_provenance, storage, storage_key, content_type
    )
    blocked_status = None
    async with SessionFactory() as db:
        async with db.begin():
            document = await db.get(Document, document_id)
            if not document:
                raise ValueError(f"Document {document_id} no longer exists")
            if document.malware_scan_status != "clean":
                blocked_status = document.malware_scan_status
                await _mark_document_scan_blocked(db, document, blocked_status)
            else:
                document.extracted_text = extracted.full_text
                document.extracted_at = datetime.now(timezone.utc)
                document.sha256 = extracted.sha256
                document.page_count = extracted.page_count
                document.extraction_method = extracted.extraction_method
                document.extraction_confidence = extracted.extraction_confidence
                await index_case_document(db, document, extracted, settings=settings)
                document.extraction_status = "completed"
                document.processing_status = "completed"
                processing_job = await db.scalar(
                    select(DocumentProcessingJob).where(
                        DocumentProcessingJob.idempotency_key == f"document:{document_id}:extract"
                    )
                )
                if processing_job:
                    processing_job.status = "completed"
                    processing_job.error_message = None

    if blocked_status is not None:
        raise DocumentScanBlockedError(
            "Document processing requires a clean malware scan; indexing was blocked."
        )


async def process_institutional_document(document_id: UUID) -> None:
    """
    Ingest an InstitutionalDocument: read its stored text, chunk it, embed,
    and write institutional_chunks. Marks retrieval_status accordingly.
    """
    async with SessionFactory() as db:
        doc = await db.get(InstitutionalDocument, document_id)
        if not doc:
            raise ValueError(f"Institutional document {document_id} no longer exists")
        if not doc.storage_key:
            raise ValueError(f"Institutional document {document_id} has no stored content")
        storage_key = doc.storage_key
        doc_id = doc.id

    content = await asyncio.to_thread(storage.read, storage_key)
    extracted = extract_bytes_with_provenance(content, "text/plain")

    async with SessionFactory() as db:
        async with db.begin():
            doc = await db.get(InstitutionalDocument, doc_id)
            if not doc:
                raise ValueError(f"Institutional document {doc_id} no longer exists")
            await index_institutional_document(db, doc, extracted, settings=settings)


async def _mark_document_scan_blocked(db, document: Document, malware_status: str) -> None:
    document.processing_status = "failed"
    document.extraction_status = "failed"
    document.retrieval_status = (
        "quarantined" if malware_status in {"infected", "quarantined"} else "blocked"
    )
    await db.execute(
        update(DocumentChunk)
        .where(DocumentChunk.document_id == document.id)
        .values(is_active=False)
    )
    processing_job = await db.scalar(
        select(DocumentProcessingJob).where(
            DocumentProcessingJob.idempotency_key
            == f"document:{document.id}:extract"
        )
    )
    if processing_job:
        processing_job.status = "failed"
        processing_job.error_message = "Document processing requires a clean malware scan."


async def process_audio_briefing(briefing_id: UUID) -> None:
    provider = settings.tts_provider.strip().lower()
    if provider == "none":
        raise RuntimeError(
            "TTS_PROVIDER is not configured. "
            "Set TTS_PROVIDER=edge_tts or TTS_PROVIDER=sapi5."
        )
    if provider not in {"sapi", "pyttsx3", "sapi5", "edge_tts"}:
        raise RuntimeError(f"Unknown TTS_PROVIDER value: '{provider}'")

    async with SessionFactory() as db:
        briefing = await db.get(CaseBriefing, briefing_id)
        audio = await db.scalar(
            select(AudioBriefing).where(AudioBriefing.briefing_id == briefing_id)
        )
        if not briefing or not audio:
            raise ValueError(f"Audio briefing {briefing_id} no longer exists")
        if briefing.status != "approved":
            raise ValueError("Only approved case briefings can be converted to audio.")
        briefing_content = briefing.content
        audio_id = audio.id

    suffix = ".mp3" if provider == "edge_tts" else ".wav"
    output_path = Path(settings.document_storage_root) / "audio" / f"{audio_id}{suffix}"
    output_path.parent.mkdir(parents=True, exist_ok=True)

    if provider in {"sapi", "pyttsx3", "sapi5"}:
        if os.name != "nt":
            raise RuntimeError(
                "The Windows SAPI TTS provider is only available on Windows. "
                "Set TTS_PROVIDER=edge_tts for cross-platform support."
            )
        await asyncio.to_thread(_synthesize_audio_sapi, briefing_content, output_path)
    else:
        # provider == "edge_tts" (only remaining valid value, validated above)
        await _synthesize_audio_edge(briefing_content, output_path)

    storage_key = output_path.relative_to(Path(settings.document_storage_root)).as_posix()

    async with SessionFactory() as db:
        async with db.begin():
            audio = await db.get(AudioBriefing, audio_id)
            if not audio:
                raise ValueError(f"Audio record {audio_id} no longer exists")
            audio.storage_key = storage_key
            audio.status = "completed"
            audio.error_message = None


async def _synthesize_audio_edge(text: str, output_path: Path) -> None:
    """Generate speech using edge-tts (cross-platform, free, no API key)."""
    import edge_tts  # type: ignore[import]
    communicate = edge_tts.Communicate(text, voice="en-US-JennyNeural")
    await communicate.save(str(output_path))
    if not output_path.is_file() or output_path.stat().st_size < 100:
        raise RuntimeError("edge-tts did not produce an audio file.")


async def process_email_notification(notification_id: UUID) -> None:
    async with SessionFactory() as db:
        async with db.begin():
            notification = await db.get(Notification, notification_id)
            if not notification:
                raise ValueError("Email notification no longer exists.")
            if notification.channel != "email":
                raise ValueError("Only email notifications can be delivered.")
            recipient = await db.get(User, notification.user_id)
            if not recipient or not recipient.email:
                raise ValueError("Email notification recipient is unavailable.")
            notification.delivery_status = "processing"
            notification.delivery_attempts += 1
            notification.last_error = None
            address = recipient.email
            subject = notification.title
            body = notification.body

    delivered = await get_email_provider(settings).send(address, subject, body)
    if not delivered:
        raise EmailDeliveryError("The configured provider did not confirm delivery.")

    async with SessionFactory() as db:
        async with db.begin():
            notification = await db.get(Notification, notification_id)
            if not notification:
                raise ValueError("Email notification no longer exists.")
            notification.delivery_status = "delivered"
            notification.last_error = None


def _synthesize_audio_sapi(text: str, output_path: Path) -> None:
    engine_instance = pyttsx3.init(driverName="sapi5")
    try:
        engine_instance.save_to_file(text, str(output_path))
        engine_instance.runAndWait()
    finally:
        engine_instance.stop()
    if not output_path.is_file() or output_path.stat().st_size <= 44:
        raise RuntimeError("Windows speech synthesis did not produce an audio file.")


def _parse_uuid(value: str) -> UUID | None:
    try:
        return UUID(value)
    except ValueError:
        return None


async def process_voice_reminder(job_id: UUID) -> None:
    """
    Process a voice_reminder background job:
    1. Generate a 6-digit OTP, store its hash on the VoiceCallJob.
    2. Build the browser call-link URL.
    3. Send an in-app Notification (and email if configured) with the link + OTP.
    4. Mark job status as link_delivered.
    """
    from app.api.routes.voice import generate_voice_otp
    from app.models.models import Notification, VoiceCallJob

    async with SessionFactory() as db:
        job = await db.get(VoiceCallJob, job_id)
        if not job:
            raise ValueError(f"VoiceCallJob {job_id} not found")
        if job.status not in {"queued", "connected", "link_delivered"}:
            logger.info("Voice reminder job %s already in terminal state %s", job_id, job.status)
            return

        otp, otp_hash = generate_voice_otp()
        job.verification_code_hash = otp_hash
        job.status = "link_delivered"

        link = f"{settings.web_base_url}/voice/{job_id}"
        body = (
            f"Your complaint {job.reference} requires your response.\n\n"
            f"Join the voice call: {link}\n\n"
            f"Your one-time verification code: {otp}\n"
            f"(Valid for {settings.voice_otp_ttl_minutes} minutes.)\n\n"
            f"If you did not expect this call, please ignore this message."
        )
        db.add(Notification(
            user_id=job.requested_by_id,
            title="Voice call link — TerraCase",
            body=body,
            channel="in_app",
        ))
        # Also queue an email notification if the provider is configured
        if settings.email_provider.strip().lower() == "smtp" and job.requested_by_id:
            email_key = f"voice_email:{job_id}"
            existing = await db.scalar(
                select(BackgroundJob).where(BackgroundJob.idempotency_key == email_key)
            )
            if not existing:
                from app.models.models import User as _User
                recipient = await db.get(_User, job.requested_by_id)
                if recipient and recipient.email:
                    # Store a minimal notification for email delivery
                    email_notif = Notification(
                        user_id=job.requested_by_id,
                        title="Voice call link — TerraCase",
                        body=body,
                        channel="email",
                        delivery_status="pending",
                    )
                    db.add(email_notif)
                    await db.flush()
                    db.add(BackgroundJob(
                        task_type="email_notification",
                        entity_type="notification",
                        entity_id=str(email_notif.id),
                        status="queued",
                        idempotency_key=email_key,
                    ))
        await db.commit()
        logger.info("Voice reminder sent for job %s, link=%s", job_id, link)


async def run_worker() -> None:
    logger.info("TerraCase background worker started")
    try:
        while True:
            if not await process_next_job():
                await asyncio.sleep(2)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run_worker())
