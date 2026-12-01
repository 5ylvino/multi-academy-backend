from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app.domain.documents.document import (
    KEEP_FOR,
    MAX_ATTEMPTS,
    CrestType,
    Document,
    DocumentKind,
    DocumentStatus,
    Letterhead,
    detect_crest_type,
    fingerprint,
)
from app.domain.shared.errors import ValidationFailed

NOW = datetime(2026, 11, 30, 9, tzinfo=UTC)


def _doc(**content: object) -> Document:
    return Document.request(
        tenant_id=uuid4(),
        kind=DocumentKind.PAYMENT_RECEIPT,
        subject_id=uuid4(),
        reference="RCT/2026/000012",
        requested_by=uuid4(),
        content={"student_name": "Adéṣọlá Ọkẹ", **content},
        now=NOW,
    )


def test_request_records_an_event_and_expires_in_a_week() -> None:
    doc = _doc()
    (event,) = doc.pull_events()
    assert event.payload()["document_id"] == str(doc.id)
    assert doc.expires_at == NOW + KEEP_FOR
    assert doc.usable(NOW)
    assert not doc.usable(NOW + KEEP_FOR)
    assert doc.storage_key == f"tenants/{doc.tenant_id}/documents/{doc.id}.pdf"


def test_filename_is_ascii_and_safe() -> None:
    assert _doc().filename == "receipt-adesola-oke-rct-2026-000012.pdf"


def test_fingerprint_ignores_key_order() -> None:
    a = fingerprint(DocumentKind.FEE_STATEMENT, {"a": 1, "b": [1, 2]})
    assert a == fingerprint(DocumentKind.FEE_STATEMENT, {"b": [1, 2], "a": 1})
    assert a != fingerprint(DocumentKind.PAYMENT_RECEIPT, {"a": 1, "b": [1, 2]})


def test_failures_are_counted_until_the_last_attempt() -> None:
    doc = _doc()
    for _ in range(MAX_ATTEMPTS - 1):
        doc.note_failure("boom")
        assert doc.status is DocumentStatus.PENDING
    doc.note_failure("x" * 500)
    assert doc.status is DocumentStatus.FAILED
    assert doc.failure is not None
    assert len(doc.failure) == 300
    assert not doc.usable(NOW)


def test_ready_records_the_file() -> None:
    doc = _doc()
    doc.mark_ready(size_bytes=1234, sha256="ab" * 32, now=NOW)
    assert (doc.status, doc.file_key, doc.size_bytes) == (
        DocumentStatus.READY,
        doc.storage_key,
        1234,
    )


def test_crest_type_comes_from_the_bytes() -> None:
    assert detect_crest_type(b"\x89PNG\r\n\x1a\n" + b"0" * 100) is CrestType.PNG
    assert detect_crest_type(b"\xff\xd8\xff" + b"0" * 100) is CrestType.JPEG
    with pytest.raises(ValidationFailed):
        detect_crest_type(b"GIF89a" + b"0" * 100)
    with pytest.raises(ValidationFailed):
        detect_crest_type(b"tiny")
    with pytest.raises(ValidationFailed):
        detect_crest_type(b"\x89PNG\r\n\x1a\n" + b"0" * (1024 * 1024))


def test_letterhead_cleans_and_limits_text() -> None:
    lh = Letterhead(tenant_id=uuid4())
    by = uuid4()
    lh.update(address=" 1  Road ", phone="", email=None, website=None, motto=None, by=by, now=NOW)
    assert (lh.address, lh.phone, lh.updated_by) == ("1 Road", None, by)
    with pytest.raises(ValidationFailed):
        lh.update(
            address="x" * 301, phone=None, email=None, website=None, motto=None, by=by, now=NOW
        )
    key = lh.set_crest(crest_type=CrestType.PNG, sha256="f" * 64, by=by, now=NOW)
    assert key.endswith("crest-ffffffffffffffff")
    assert lh.remove_crest(by=by, now=NOW) == key
    assert lh.crest_key is None
