"""Event handlers that send identity emails."""

from __future__ import annotations

from collections.abc import Mapping
from html import escape
from typing import Any
from urllib.parse import quote

from app.use_cases.shared.ports import EmailMessage, EmailSender


class SendInviteEmail:
    """Handles ``identity.user_invited``."""

    def __init__(self, *, email: EmailSender, school_app_url: str) -> None:
        self._email = email
        self._base = school_app_url.rstrip("/")

    async def __call__(self, payload: Mapping[str, Any]) -> None:
        slug = quote(str(payload["school_slug"]))
        token = quote(str(payload["token"]))
        link = f"{self._base}/{slug}/accept-invite?token={token}"
        school = str(payload["school_name"])
        name = str(payload["full_name"])
        text = (
            f"Hello {name},\n\n{school} has invited you to MA-SMS.\n"
            f"Set your password here (the link works for 7 days):\n{link}\n"
        )
        html = (
            f"<p>Hello {escape(name)},</p><p>{escape(school)} has invited you to MA-SMS.</p>"
            f'<p><a href="{escape(link)}">Set your password</a> (the link works for 7 days).</p>'
        )
        await self._email.send(
            EmailMessage(
                to=str(payload["email"]),
                subject=f"You're invited to {school} on MA-SMS",
                text=text,
                html=html,
            )
        )


class SendPasswordResetEmail:
    """Handles ``identity.password_reset_requested``."""

    def __init__(self, *, email: EmailSender, school_app_url: str, console_app_url: str) -> None:
        self._email = email
        self._school = school_app_url.rstrip("/")
        self._console = console_app_url.rstrip("/")

    async def __call__(self, payload: Mapping[str, Any]) -> None:
        token = quote(str(payload["token"]))
        slug = payload.get("school_slug")
        if payload.get("realm") == "school" and slug:
            link = f"{self._school}/{quote(str(slug))}/reset-password?token={token}"
            where = str(payload.get("school_name") or "your school")
        else:
            link = f"{self._console}/reset-password?token={token}"
            where = "the MA-SMS console"
        name = str(payload["full_name"])
        minutes = int(payload.get("expires_in_minutes", 30))
        text = (
            f"Hello {name},\n\nSomeone asked to reset your password for {where} on MA-SMS.\n"
            f"Choose a new password here (the link works once, for {minutes} minutes):\n{link}\n\n"
            "If this wasn't you, ignore this email. Your password stays the same.\n"
        )
        html = (
            f"<p>Hello {escape(name)},</p>"
            f"<p>Someone asked to reset your password for {escape(where)} on MA-SMS.</p>"
            f'<p><a href="{escape(link)}">Choose a new password</a> '
            f"(the link works once, for {minutes} minutes).</p>"
            "<p>If this wasn't you, ignore this email. Your password stays the same.</p>"
        )
        await self._email.send(
            EmailMessage(
                to=str(payload["email"]), subject="Reset your MA-SMS password", text=text, html=html
            )
        )


class SendPasswordChangedEmail:
    """Handles ``identity.password_changed``: tell the person, in case it wasn't them."""

    def __init__(self, *, email: EmailSender) -> None:
        self._email = email

    async def __call__(self, payload: Mapping[str, Any]) -> None:
        if not payload.get("email"):
            return
        name = str(payload["full_name"])
        how = "reset" if payload.get("how") == "reset" else "changed"
        text = (
            f"Hello {name},\n\nYour MA-SMS password was just {how}, and your other devices "
            "were signed out.\n\nIf this wasn't you, reset your password now and tell your "
            "school administrator.\n"
        )
        html = (
            f"<p>Hello {escape(name)},</p><p>Your MA-SMS password was just {how}, and your "
            "other devices were signed out.</p><p>If this wasn't you, reset your password now "
            "and tell your school administrator.</p>"
        )
        await self._email.send(
            EmailMessage(
                to=str(payload["email"]),
                subject=f"Your MA-SMS password was {how}",
                text=text,
                html=html,
            )
        )
