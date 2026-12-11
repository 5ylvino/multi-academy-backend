"""PDF documents end to end: ask, render in the background, download; plus the letterhead."""

from __future__ import annotations

import io
from typing import Any

import asyncpg
import httpx
import pytest
from PIL import Image
from pypdf import PdfReader

from app.infrastructure.clock import SystemClock
from app.infrastructure.container import Container
from app.infrastructure.documents.pdf import ReportLabRenderer
from app.infrastructure.persistence.sqlalchemy.unit_of_work import SqlAlchemyUnitOfWorkFactory
from app.infrastructure.storage.local import LocalObjectStore
from app.use_cases.documents.rendering import RenderDocument
from app.use_cases.shared.printable import Printable
from tests.integration.conftest import Mailbox
from tests.integration.helpers import bearer
from tests.integration.test_finance_flows import FIN, _fee, _key
from tests.integration.test_gradebook import AS, _gradebook_school
from tests.integration.test_payment_proofs_flows import _parent
from tests.integration.test_results import _approved

pytestmark = pytest.mark.integration

DOCS = "/api/v1/documents"


def _png() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (120, 120), (20, 60, 140)).save(out, format="PNG")
    return out.getvalue()


def _renderer(container: Container, renderer: Any = None) -> RenderDocument:
    return RenderDocument(
        uow_factory=SqlAlchemyUnitOfWorkFactory(
            container.session_factory, console=container.console_session_factory
        ),
        clock=SystemClock(),
        store=LocalObjectStore(container.settings.object_store_path),
        renderer=renderer or ReportLabRenderer(),
    )


async def _render_pending(container: Container, mailbox: Mailbox) -> int:
    await container.outbox.run_once()
    render = _renderer(container)
    events = [p for n, p in mailbox.events if n == "documents.requested"]
    for payload in events:
        await render(payload)  # already-made documents are skipped
    return len(events)


async def _pdf_text(client: httpx.AsyncClient, who: dict[str, Any], doc_id: str) -> str:
    r = await client.get(f"{DOCS}/{doc_id}/file", headers=bearer(who))
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "application/pdf"
    assert r.headers["content-disposition"].startswith("attachment;")
    assert r.headers["cache-control"] == "private, no-store"
    reader = PdfReader(io.BytesIO(r.content))
    return "\n".join(page.extract_text() for page in reader.pages)


async def test_letterhead_and_crest(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox
) -> None:
    sc = await _gradebook_school(client, container, mailbox, "lhead")
    d, b = sc["director"], sc["bursar"]
    empty = await client.get("/api/v1/letterhead", headers=bearer(d))
    assert empty.status_code == 200, empty.text
    assert (empty.json()["address"], empty.json()["has_crest"]) == (None, False)
    body = {"address": "  12 Ṣàngó Road,   Ibadan ", "phone": "+234 800 000 0000", "motto": "Light"}
    assert (await client.put("/api/v1/letterhead", headers=bearer(b), json=body)).status_code == 403
    saved = await client.put("/api/v1/letterhead", headers=bearer(d), json=body)
    assert saved.status_code == 200, saved.text
    assert saved.json()["address"] == "12 Ṣàngó Road, Ibadan"

    bad = await client.put(
        "/api/v1/letterhead/crest",
        headers=bearer(d),
        files={
            "file": ("crest.png", b"<svg xmlns='http://www.w3.org/2000/svg'/>" * 4, "image/png")
        },
    )
    assert (bad.status_code, bad.json()["code"]) == (422, "unsupported_file")
    up = await client.put(
        "/api/v1/letterhead/crest",
        headers=bearer(d),
        files={"file": ("c.png", _png(), "image/png")},
    )
    assert up.status_code == 200, up.text
    assert up.json()["has_crest"] is True
    crest = await client.get("/api/v1/letterhead/crest", headers=bearer(d))
    assert (crest.status_code, crest.headers["content-type"]) == (200, "image/png")
    assert crest.content == _png()
    gone = await client.delete("/api/v1/letterhead/crest", headers=bearer(d))
    assert gone.json()["has_crest"] is False
    assert (await client.get("/api/v1/letterhead/crest", headers=bearer(d))).status_code == 404


async def test_statements_receipts_and_report_cards(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox, owner_dsn: str
) -> None:
    sc = await _gradebook_school(client, container, mailbox, "docs")
    parent = await _parent(client, container, mailbox, sc, "docs")
    d, b, teacher, principal = sc["director"], sc["bursar"], sc["teacher"], sc["principal"]
    ada, bola = sc["s1"]["user_id"], sc["s2"]["user_id"]
    await client.put(
        "/api/v1/letterhead", headers=bearer(d), json={"address": "12 Ṣàngó Road, Ibadan"}
    )
    await client.put(
        "/api/v1/letterhead/crest",
        headers=bearer(d),
        files={"file": ("c.png", _png(), "image/png")},
    )

    # Fees: Ada is billed 100,000 and pays 40,000 in cash.
    await _fee(client, b, name="Tuition", amount_minor=10_000_000)
    assert (await client.post(f"{FIN}/billing-runs", headers=bearer(b), json={})).status_code == 200
    paid = await client.post(
        f"{FIN}/payments",
        headers={**bearer(b), **_key(1)},
        json={"student_id": ada, "amount_minor": 4_000_000, "method": "cash"},
    )
    assert paid.status_code == 201, paid.text
    payment = paid.json()

    # A parent asks for their child's statement; asking again returns the same document.
    asked = await client.post(
        f"{DOCS}/fee-statements", headers=bearer(parent), json={"student_id": ada}
    )
    assert asked.status_code == 202, asked.text
    doc = asked.json()
    assert (doc["status"], doc["kind"]) == ("pending", "fee_statement")
    assert doc["filename"].startswith("fee-statement-ada-obi-20")
    assert not doc["filename"].endswith("-statement.pdf")
    again = await client.post(
        f"{DOCS}/fee-statements", headers=bearer(parent), json={"student_id": ada}
    )
    assert again.json()["id"] == doc["id"]
    # Not their child: refused exactly as the statement itself is.
    other = await client.post(
        f"{DOCS}/fee-statements", headers=bearer(parent), json={"student_id": bola}
    )
    assert other.status_code in (403, 404), other.text
    early = await client.get(f"{DOCS}/{doc['id']}/file", headers=bearer(parent))
    assert (early.status_code, early.json()["code"]) == (409, "document_not_ready")

    assert await _render_pending(container, mailbox) == 1
    ready = (await client.get(f"{DOCS}/{doc['id']}", headers=bearer(parent))).json()
    assert ready["status"] == "ready"
    assert ready["size_bytes"] > 1000
    text = await _pdf_text(client, parent, doc["id"])
    for expected in ("Fee statement", "Ada Obi", "₦60,000.00", "₦100,000.00", "Ṣàngó Road"):
        assert expected in text, expected
    # Someone else can't see or download it, even staff.
    assert (await client.get(f"{DOCS}/{doc['id']}", headers=bearer(b))).status_code == 404
    assert (await client.get(f"{DOCS}/{doc['id']}/file", headers=bearer(b))).status_code == 404

    # The bursar prints the receipt.
    receipt = await client.post(
        f"{DOCS}/receipts", headers=bearer(b), json={"payment_id": payment["id"]}
    )
    assert receipt.status_code == 202, receipt.text
    await _render_pending(container, mailbox)
    text = await _pdf_text(client, b, receipt.json()["id"])
    for expected in ("Payment receipt", payment["receipt_number"], "₦40,000.00", "Cash"):
        assert expected in text, expected
    # The parent may print the same receipt; a stranger's payment id is not found.
    mine = await client.post(
        f"{DOCS}/receipts", headers=bearer(parent), json={"payment_id": payment["id"]}
    )
    assert mine.status_code == 202, mine.text
    assert (
        await client.post(
            f"{DOCS}/receipts",
            headers=bearer(parent),
            json={"payment_id": "01a22ab5-0000-7000-8000-000000000000"},
        )
    ).status_code == 404

    # Report cards: the class teacher may print a preview before release; families wait.
    await _approved(client, sc, "MTH", enter=sc["maths"], approve=principal)
    await _approved(client, sc, "ENG", enter=principal, approve=sc["vice"])
    term = sc["term_id"]
    body = {"term_id": term, "student_id": ada}
    preview = await client.post(f"{DOCS}/report-cards", headers=bearer(teacher), json=body)
    assert preview.status_code == 202, preview.text
    hidden = await client.post(f"{DOCS}/report-cards", headers=bearer(parent), json=body)
    assert (hidden.status_code, hidden.json()["code"]) == (404, "not_released")
    await _render_pending(container, mailbox)
    text = await _pdf_text(client, teacher, preview.json()["id"])
    assert "PREVIEW" in text
    assert "Mathematics" in text
    board = f"{AS}/terms/{term}/classes/{sc['classes']['P3']}"
    assert (await client.post(f"{board}/release", headers=bearer(principal))).status_code == 200
    card = await client.post(f"{DOCS}/report-cards", headers=bearer(parent), json=body)
    assert card.status_code == 202, card.text
    await _render_pending(container, mailbox)
    text = await _pdf_text(client, parent, card.json()["id"])
    for expected in ("Report card", "Ada Obi", "Mathematics", "English", "2nd of 2"):
        assert expected in text, expected
    assert "PREVIEW" not in text

    # Every request is in the school's audit trail.
    trail = await client.get(
        "/api/v1/audit-events", headers=bearer(d), params={"action": "documents.requested"}
    )
    assert trail.status_code == 200, trail.text
    assert len(trail.json()["items"]) >= 5

    # Expired files are deleted by the worker's clean-up.
    conn = await asyncpg.connect(owner_dsn)
    try:
        await conn.execute("SET app.rls_bypass = 'on'")
        await conn.execute(
            "UPDATE documents SET expires_at = now() - interval '1 minute' WHERE id = $1",
            doc["id"],
        )
    finally:
        await conn.close()
    assert await container.use_cases.documents.purge_expired() >= 1
    assert (await client.get(f"{DOCS}/{doc['id']}", headers=bearer(parent))).status_code == 404


class _Broken:
    def render(self, page: Printable) -> bytes:
        raise RuntimeError("renderer down")


async def test_a_document_that_keeps_failing_is_marked_failed(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox
) -> None:
    sc = await _gradebook_school(client, container, mailbox, "docfail")
    d = sc["director"]
    asked = await client.post(
        f"{DOCS}/fee-statements", headers=bearer(d), json={"student_id": sc["s1"]["user_id"]}
    )
    assert asked.status_code == 202, asked.text
    await container.outbox.run_once()
    (payload,) = [p for n, p in mailbox.events if n == "documents.requested"]
    broken = _renderer(container, _Broken())
    for _ in range(3):
        with pytest.raises(RuntimeError):
            await broken(payload)
    view = (await client.get(f"{DOCS}/{asked.json()['id']}", headers=bearer(d))).json()
    assert view["status"] == "failed"
    assert view["failure"] == "We couldn't make this file. Please try again later."
    # Asking again starts afresh instead of returning the failed one.
    retry = await client.post(
        f"{DOCS}/fee-statements", headers=bearer(d), json={"student_id": sc["s1"]["user_id"]}
    )
    assert retry.json()["id"] != asked.json()["id"]
    assert retry.json()["status"] == "pending"
