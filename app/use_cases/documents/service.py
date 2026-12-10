"""Ask for a PDF, check on it, and download it.

Who may see the data is decided by the use case that already owns it (the report card, the
statement, the payment). This one takes a snapshot of what that use case returns, stores it with
the request, and leaves the layout to the worker. Only the person who asked can open the file.

Asking twice for the same content returns the same document, so a parent tapping "Download"
repeatedly costs one render.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from app.domain.documents.document import (
    Document,
    DocumentKind,
    DocumentStatus,
    fingerprint,
)
from app.domain.identity.roles import Realm
from app.domain.shared.errors import Conflict, NotFound
from app.use_cases.assessment.results import Results
from app.use_cases.finance.payments import Payments
from app.use_cases.finance.statements import Statements
from app.use_cases.shared import audit
from app.use_cases.shared.ports import (
    Clock,
    ObjectStore,
    RateLimiter,
    Scope,
    UnitOfWork,
    UnitOfWorkFactory,
)
from app.use_cases.shared.principal import Principal

#: Rendering costs CPU; this is generous for people and stops a script.
REQUESTS_PER_WINDOW = 30
WINDOW_SECONDS = 600


@dataclass(frozen=True, slots=True)
class DocumentView:
    id: UUID
    kind: str
    status: str
    filename: str
    size_bytes: int | None
    created_at: datetime
    ready_at: datetime | None
    expires_at: datetime
    failure: str | None

    @classmethod
    def of(cls, d: Document) -> DocumentView:
        return cls(
            id=d.id,
            kind=d.kind.value,
            status=d.status.value,
            filename=d.filename,
            size_bytes=d.size_bytes,
            created_at=d.created_at,
            ready_at=d.ready_at,
            expires_at=d.expires_at,
            # The worker's error stays in the logs; the person sees a plain message.
            failure="We couldn't make this file. Please try again later."
            if d.status is DocumentStatus.FAILED
            else None,
        )


@dataclass(frozen=True, slots=True)
class DocumentFile:
    content: bytes
    filename: str


def _json_safe(value: dict[str, Any]) -> dict[str, Any]:
    """Decimals, dates and UUIDs become strings, exactly as they'll be stored."""
    safe: dict[str, Any] = json.loads(json.dumps(value, default=str))
    return safe


class Documents:
    def __init__(
        self,
        *,
        uow_factory: UnitOfWorkFactory,
        clock: Clock,
        store: ObjectStore,
        limiter: RateLimiter,
        results: Results,
        statements: Statements,
        payments: Payments,
    ) -> None:
        self._uow_factory = uow_factory
        self._clock = clock
        self._store = store
        self._limiter = limiter
        self._results = results
        self._statements = statements
        self._payments = payments

    # ---- asking for a document -----------------------------------------------------------------

    async def report_card(
        self, actor: Principal, *, term_id: UUID, student_id: UUID
    ) -> DocumentView:
        actor.require_realm(Realm.SCHOOL)
        await self._throttle(actor)
        card = await self._results.report_card(actor, term_id=term_id, student_id=student_id)
        content = {"student_name": card["student"]["name"], "card": card}
        return await self._request(
            actor,
            DocumentKind.REPORT_CARD,
            subject_id=student_id,
            reference=str(card["term"]["name"]),
            content=content,
        )

    async def fee_statement(self, actor: Principal, *, student_id: UUID) -> DocumentView:
        actor.require_realm(Realm.SCHOOL)
        await self._throttle(actor)
        view = await self._statements.statement(actor, student_id)
        content = {
            "student_name": view.full_name,
            "currency": view.currency,
            "totals": {
                "invoiced": view.invoiced.amount_minor,
                "paid": view.paid.amount_minor,
                "refunded": view.refunded.amount_minor,
                "owed": view.owed.amount_minor,
                "credit": view.credit.amount_minor,
                "net_due": view.net_due.amount_minor,
            },
            "lines": [asdict(line) for line in view.lines],
        }
        return await self._request(
            actor,
            DocumentKind.FEE_STATEMENT,
            subject_id=student_id,
            # Dated, so files from different days don't share a name (and the name doesn't
            # repeat "statement", which the kind already says).
            reference=self._clock.now().date().isoformat(),
            content=content,
            with_class=True,
        )

    async def receipt(self, actor: Principal, *, payment_id: UUID) -> DocumentView:
        actor.require_realm(Realm.SCHOOL)
        await self._throttle(actor)
        payment = await self._payments.get(actor, payment_id)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            names = await uow.users.school_names({payment.student_id, payment.recorded_by})
            allocations = []
            for a in payment.allocations:
                invoice = await uow.finance.get_invoice(a.invoice_id)
                allocations.append(
                    {
                        "invoice_number": invoice.number if invoice else str(a.invoice_id)[:8],
                        "amount_minor": a.amount.amount_minor,
                    }
                )
        content = {
            "student_name": names.get(payment.student_id, ""),
            "receipt_number": payment.receipt_number,
            "currency": payment.amount.currency,
            "amount_minor": payment.amount.amount_minor,
            "method": payment.method,
            "reference": payment.reference,
            "received_on": payment.received_on.isoformat(),
            "recorded_by_name": names.get(payment.recorded_by),
            "allocations": allocations,
            "unused_credit_minor": payment.unused_credit.amount_minor,
            "reversed_at": payment.reversed_at.isoformat() if payment.reversed_at else None,
            "reversal_reason": payment.reversal_reason,
        }
        return await self._request(
            actor,
            DocumentKind.PAYMENT_RECEIPT,
            subject_id=payment.student_id,
            reference=payment.receipt_number,
            content=content,
            with_class=True,
        )

    # ---- checking and downloading ----------------------------------------------------------------

    async def get(self, actor: Principal, document_id: UUID) -> DocumentView:
        actor.require_realm(Realm.SCHOOL)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            return DocumentView.of(await self._own(uow, actor, document_id))

    async def file(self, actor: Principal, document_id: UUID) -> DocumentFile:
        actor.require_realm(Realm.SCHOOL)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            doc = await self._own(uow, actor, document_id)
        if doc.status is not DocumentStatus.READY or doc.file_key is None:
            raise Conflict(
                "This file isn't ready yet.",
                code="document_not_ready",
                details={"status": doc.status.value},
            )
        content = await self._store.get(doc.file_key)
        if hashlib.sha256(content).hexdigest() != doc.sha256:
            raise Conflict("The stored file doesn't match what was made.")
        return DocumentFile(content=content, filename=doc.filename)

    async def purge_expired(self, *, limit: int = 200) -> int:
        """Deletes expired files and their records. Safe on several workers at once."""
        async with self._uow_factory(Scope.platform_wide()) as uow:
            expired = await uow.documents.expired(self._clock.now(), limit)
            for doc in expired:
                if doc.file_key:
                    await self._store.delete(doc.file_key)
                await uow.documents.delete(doc.id)
            await uow.commit()  # audit: not needed. Housekeeping of temporary copies.
        return len(expired)

    # ---- helpers ---------------------------------------------------------------------------------

    async def _throttle(self, actor: Principal) -> None:
        await self._limiter.hit(
            f"documents:{actor.user_id}", limit=REQUESTS_PER_WINDOW, window_seconds=WINDOW_SECONDS
        )

    @staticmethod
    async def _own(uow: UnitOfWork, actor: Principal, document_id: UUID) -> Document:
        doc = await uow.documents.get(document_id)
        # Someone else's document is reported as missing, so ids can't be probed.
        if doc is None or doc.requested_by != actor.user_id:
            raise NotFound("Document not found.")
        return doc

    async def _request(
        self,
        actor: Principal,
        kind: DocumentKind,
        *,
        subject_id: UUID,
        reference: str,
        content: dict[str, Any],
        with_class: bool = False,
    ) -> DocumentView:
        tenant_id = actor.school_tenant_id
        now = self._clock.now()
        async with self._uow_factory(Scope.tenant(tenant_id)) as uow:
            tenant = await uow.tenants.get(tenant_id)
            if tenant is None:
                raise NotFound("School not found.")
            if with_class:
                content["class_name"] = await _class_name(uow, subject_id)
            body = _json_safe(content)
            # Reuse before stamping the time, so the same content gives the same fingerprint.
            existing = await uow.documents.reusable(actor.user_id, fingerprint(kind, body), now)
            if existing is not None:
                await uow.rollback()
                return DocumentView.of(existing)
            doc = Document.request(
                tenant_id=tenant_id,
                kind=kind,
                subject_id=subject_id,
                reference=reference,
                requested_by=actor.user_id,
                content=body,
                now=now,
            )
            # Print details that must not change the fingerprint.
            doc.content = {**body, "generated_at": now.isoformat(), "timezone": tenant.timezone}
            await uow.documents.add(doc)
            for event in doc.pull_events():
                uow.publish(event)
            uow.audit(
                audit.by(
                    actor,
                    "documents.requested",
                    target_type="document",
                    target_id=doc.id,
                    kind=kind.value,
                    student_id=str(subject_id),
                    reference=doc.reference,
                )
            )
            await uow.commit()
        return DocumentView.of(doc)


async def _class_name(uow: UnitOfWork, student_id: UUID) -> str | None:
    term = await uow.academics.current_term()
    if term is None:
        return None
    class_id = await uow.academics.class_of_student(student_id, term.session_id)
    if class_id is None:
        return None
    cls = await uow.academics.get_class(class_id)
    return cls.name if cls else None
