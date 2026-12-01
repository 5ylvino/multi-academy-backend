"""A printable document, made in the background from a snapshot taken when it was asked for.

The snapshot is taken by the use case that already decides who may see the data (the report card,
the statement, the receipt), so the worker only lays it out. The same request for the same
content returns the file already made instead of making another.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any
from uuid import UUID

from app.domain.shared.entity import AggregateRoot
from app.domain.shared.errors import ValidationFailed
from app.domain.shared.events import DomainEvent
from app.domain.shared.ids import new_id

#: Files are made on request and kept for a week; asking again after that makes a fresh one.
KEEP_FOR = timedelta(days=7)
#: Rendering is retried by the outbox; after this many failures the document is marked failed.
MAX_ATTEMPTS = 3
MAX_CREST_BYTES = 1024 * 1024
_FILENAME_UNSAFE = re.compile(r"[^A-Za-z0-9]+")


class DocumentKind(StrEnum):
    REPORT_CARD = "report_card"
    FEE_STATEMENT = "fee_statement"
    PAYMENT_RECEIPT = "payment_receipt"

    @property
    def label(self) -> str:
        return {
            "report_card": "report-card",
            "fee_statement": "fee-statement",
            "payment_receipt": "receipt",
        }[self.value]


class DocumentStatus(StrEnum):
    PENDING = "pending"
    READY = "ready"
    FAILED = "failed"


def _ascii(text: str) -> str:
    """Letters without their marks (Adéṣọlá becomes Adesola), for a portable file name."""
    decomposed = unicodedata.normalize("NFKD", text)
    return (
        "".join(c for c in decomposed if not unicodedata.combining(c))
        .encode("ascii", "ignore")
        .decode()
    )


def fingerprint(kind: DocumentKind, content: dict[str, Any]) -> str:
    """Stable hash of what the document shows. Same content, same file."""
    canonical = json.dumps(
        {"kind": kind.value, "content": content}, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


@dataclass(frozen=True, kw_only=True)
class DocumentRequested(DomainEvent):
    name = "documents.requested"

    document_id: UUID


@dataclass(kw_only=True, eq=False)
class Document(AggregateRoot):
    tenant_id: UUID
    kind: DocumentKind
    #: The student the document is about.
    subject_id: UUID
    #: Human reference shown in the file name: term name, receipt number or "statement".
    reference: str
    requested_by: UUID
    fingerprint: str
    content: dict[str, Any]
    status: DocumentStatus
    created_at: datetime
    expires_at: datetime
    attempts: int = 0
    file_key: str | None = None
    size_bytes: int | None = None
    sha256: str | None = None
    failure: str | None = None
    ready_at: datetime | None = None

    @classmethod
    def request(
        cls,
        *,
        tenant_id: UUID,
        kind: DocumentKind,
        subject_id: UUID,
        reference: str,
        requested_by: UUID,
        content: dict[str, Any],
        now: datetime,
    ) -> Document:
        doc = cls(
            id=new_id(),
            tenant_id=tenant_id,
            kind=kind,
            subject_id=subject_id,
            reference=reference.strip()[:80],
            requested_by=requested_by,
            fingerprint=fingerprint(kind, content),
            content=content,
            status=DocumentStatus.PENDING,
            created_at=now,
            expires_at=now + KEEP_FOR,
        )
        doc.record(DocumentRequested(tenant_id=tenant_id, document_id=doc.id))
        return doc

    @property
    def storage_key(self) -> str:
        return f"tenants/{self.tenant_id}/documents/{self.id}.pdf"

    @property
    def filename(self) -> str:
        name = str(self.content.get("student_name") or "")
        parts = [self.kind.label, name, self.reference]
        slug = "-".join(
            p for p in (_FILENAME_UNSAFE.sub("-", _ascii(x)).strip("-") for x in parts) if p
        )
        return f"{slug.lower()[:120]}.pdf"

    def usable(self, now: datetime) -> bool:
        return self.status is not DocumentStatus.FAILED and self.expires_at > now

    def mark_ready(self, *, size_bytes: int, sha256: str, now: datetime) -> None:
        self.status = DocumentStatus.READY
        self.file_key = self.storage_key
        self.size_bytes = size_bytes
        self.sha256 = sha256
        self.failure = None
        self.ready_at = now

    def note_failure(self, reason: str) -> None:
        """Counts a failed attempt; the last allowed attempt marks the document failed."""
        self.attempts += 1
        self.failure = reason[:300]
        if self.attempts >= MAX_ATTEMPTS:
            self.status = DocumentStatus.FAILED


class CrestType(StrEnum):
    PNG = "image/png"
    JPEG = "image/jpeg"


def detect_crest_type(data: bytes) -> CrestType:
    """From the file's own bytes. PNG and JPEG print reliably; anything else is refused."""
    if len(data) < 64:
        raise ValidationFailed("That image is empty or too small.", details={"field": "file"})
    if len(data) > MAX_CREST_BYTES:
        raise ValidationFailed("Upload an image of up to 1 MB.", details={"field": "file"})
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return CrestType.PNG
    if data.startswith(b"\xff\xd8\xff"):
        return CrestType.JPEG
    raise ValidationFailed(
        "Upload a PNG or JPEG image.", code="unsupported_file", details={"field": "file"}
    )


def _clean(value: str | None, limit: int, field: str) -> str | None:
    if value is None:
        return None
    text = " ".join(value.split())
    if not text:
        return None
    if len(text) > limit:
        raise ValidationFailed(f"Keep this to {limit} characters.", details={"field": field})
    return text


@dataclass(kw_only=True, eq=False)
class Letterhead:
    """What the school prints at the top of its documents."""

    tenant_id: UUID
    address: str | None = None
    phone: str | None = None
    email: str | None = None
    website: str | None = None
    motto: str | None = None
    crest_key: str | None = None
    crest_type: CrestType | None = None
    crest_sha256: str | None = None
    updated_at: datetime | None = None
    updated_by: UUID | None = None

    def update(
        self,
        *,
        address: str | None,
        phone: str | None,
        email: str | None,
        website: str | None,
        motto: str | None,
        by: UUID,
        now: datetime,
    ) -> None:
        self.address = _clean(address, 300, "address")
        self.phone = _clean(phone, 60, "phone")
        self.email = _clean(email, 254, "email")
        self.website = _clean(website, 200, "website")
        self.motto = _clean(motto, 160, "motto")
        self.updated_at, self.updated_by = now, by

    def set_crest(self, *, crest_type: CrestType, sha256: str, by: UUID, now: datetime) -> str:
        """Returns the storage key; a new key per image, so a cached old crest is never served."""
        self.crest_key = f"tenants/{self.tenant_id}/letterhead/crest-{sha256[:16]}"
        self.crest_type, self.crest_sha256 = crest_type, sha256
        self.updated_at, self.updated_by = now, by
        return self.crest_key

    def remove_crest(self, *, by: UUID, now: datetime) -> str | None:
        old = self.crest_key
        self.crest_key = self.crest_type = self.crest_sha256 = None
        self.updated_at, self.updated_by = now, by
        return old
