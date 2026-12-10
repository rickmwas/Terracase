"""
Seed the institutional legal corpus.

Loads curated reference texts (Advocates Act excerpts, ACC procedure notes)
as InstitutionalDocument rows and queues an `institutional_ingest` background
job per document so the worker indexes them into institutional_chunks.

Usage (from apps/api, with Postgres + worker running):
    python -m app.scripts.seed_institutional_corpus
"""
from __future__ import annotations

import asyncio
import hashlib
import sys
from pathlib import Path

from sqlalchemy import select

from app.core.database import SessionFactory
from app.models.models import BackgroundJob, InstitutionalDocument
from app.services.storage import get_document_storage

# (file, title, doc_type, citation_code)
SOURCES = [
    (
        "advocates-act-excerpts.txt",
        "Advocates Act (Cap. 16) — Selected Provisions",
        "statute",
        "ADVACT-SELECTIONS",
    ),
    (
        "acc-procedure-notes.txt",
        "ACC Complaint Handling Procedure Notes",
        "procedure",
        "ACC-PROC-NOTES",
    ),
]

CORPUS_DIR = Path(__file__).resolve().parents[4] / "docs" / "legal-corpus"


async def seed() -> int:
    storage = get_document_storage()
    queued = 0
    async with SessionFactory() as db:
        async with db.begin():
            for file_name, title, doc_type, citation in SOURCES:
                path = CORPUS_DIR / file_name
                if not path.is_file():
                    print(f"  ! missing source file: {path}", file=sys.stderr)
                    continue
                content = path.read_bytes()

                sha = hashlib.sha256(content).hexdigest()
                existing = await db.scalar(
                    select(InstitutionalDocument).where(
                        InstitutionalDocument.sha256 == sha
                    )
                )
                if existing:
                    print(f"  = already ingested: {title} (sha match)")
                    continue

                # Store the raw text and record its key
                _, storage_key = storage.save("institutional", file_name, content)

                doc = InstitutionalDocument(
                    title=title,
                    doc_type=doc_type,
                    citation_code=citation,
                    language="en",
                    version=1,
                    is_active=True,
                    sha256=sha,
                    storage_key=storage_key,
                    retrieval_status="pending",
                )
                db.add(doc)
                await db.flush()
                db.add(BackgroundJob(
                    task_type="institutional_ingest",
                    entity_type="institutional_document",
                    entity_id=str(doc.id),
                    status="queued",
                    idempotency_key=f"institutional:{doc.id}:ingest",
                ))
                queued += 1
                print(f"  + queued: {title} ({doc.id})")
    return queued


def main() -> None:
    print("Seeding institutional corpus…")
    count = asyncio.run(seed())
    print(f"Done. {count} document(s) queued for ingestion.")
    print("Start the worker to index them:  python -m app.worker")


if __name__ == "__main__":
    main()
