"""Enquiry domain events."""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar
from uuid import UUID

from app.domain.shared.events import DomainEvent


@dataclass(frozen=True, kw_only=True)
class EnquiryReceived(DomainEvent):
    """Carries only the id: the person's details stay in the enquiries table, not the outbox."""

    name: ClassVar[str] = "enquiries.received"
    enquiry_id: UUID
