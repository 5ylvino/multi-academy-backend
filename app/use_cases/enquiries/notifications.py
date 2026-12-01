"""Emails for a new enquiry: a confirmation to the person, and a heads-up to the sales inbox.

Run by the worker from the outbox. The event carries only the enquiry id; the details are read
here, so names and email addresses never sit in the outbox.
"""

from __future__ import annotations

from collections.abc import Mapping
from html import escape
from typing import Any
from uuid import UUID

from app.domain.enquiries.enquiry import Enquiry, EnquiryKind
from app.use_cases.shared.ports import EmailMessage, EmailSender, Scope, UnitOfWorkFactory


def _what(enquiry: Enquiry) -> str:
    return "demo request" if enquiry.kind is EnquiryKind.DEMO else "message"


class SendEnquiryEmails:
    """Handles ``enquiries.received``."""

    def __init__(
        self,
        *,
        email: EmailSender,
        uow_factory: UnitOfWorkFactory,
        sales_inbox: str | None,
        console_app_url: str,
    ) -> None:
        self._email = email
        self._uow_factory = uow_factory
        self._sales_inbox = sales_inbox
        self._console = console_app_url.rstrip("/")

    async def __call__(self, payload: Mapping[str, Any]) -> None:
        enquiry_id = UUID(str(payload["enquiry_id"]))
        async with self._uow_factory(Scope.platform_wide(), read_only=True) as uow:
            enquiry = await uow.enquiries.get(enquiry_id)
        if enquiry is None:
            return
        if self._sales_inbox:
            await self._email.send(self._for_sales(enquiry, self._sales_inbox))
        await self._email.send(self._for_person(enquiry))

    def _for_person(self, e: Enquiry) -> EmailMessage:
        what = _what(e)
        follow_up = (
            "We'll get in touch within one working day to set up a walkthrough with your own "
            "levels, fees and classes."
            if e.kind is EnquiryKind.DEMO
            else "We'll reply within one working day."
        )
        text = (
            f"Hello {e.name},\n\n"
            f"Thank you for contacting MA-SMS. We have your {what} for {e.organization}.\n"
            f"{follow_up}\n\n"
            f"Your reference is {e.reference}.\n\n"
            "The MA-SMS team"
        )
        html = (
            f"<p>Hello {escape(e.name)},</p>"
            f"<p>Thank you for contacting MA-SMS. We have your {what} for "
            f"<strong>{escape(e.organization)}</strong>.<br>{follow_up}</p>"
            f"<p>Your reference is <strong>{escape(e.reference)}</strong>.</p>"
            "<p>The MA-SMS team</p>"
        )
        return EmailMessage(
            to=e.email, subject=f"We received your {what} ({e.reference})", text=text, html=html
        )

    def _for_sales(self, e: Enquiry, inbox: str) -> EmailMessage:
        link = f"{self._console}/enquiries/{e.id}"
        rows = [
            ("Reference", e.reference),
            ("Type", "Demo request" if e.kind is EnquiryKind.DEMO else "Contact"),
            ("School", e.organization),
            ("Name", e.name),
            ("Email", e.email),
            ("Phone", e.phone or "Not given"),
        ]
        text = "\n".join(f"{k}: {v}" for k, v in rows)
        if e.message:
            text += f"\n\n{e.message}"
        text += f"\n\nOpen it in the console: {link}"
        html = (
            "<table>"
            + "".join(
                f"<tr><td><strong>{escape(k)}</strong></td><td>{escape(v)}</td></tr>"
                for k, v in rows
            )
            + "</table>"
            + (f'<p style="white-space:pre-wrap">{escape(e.message)}</p>' if e.message else "")
            + f'<p><a href="{escape(link)}">Open it in the console</a></p>'
        )
        subject = f"New {_what(e)} from {e.organization} ({e.reference})"
        return EmailMessage(to=inbox, subject=subject, text=text, html=html)
