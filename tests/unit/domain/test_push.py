"""Push registrations and what a phone's lock screen may show."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app.domain.communication.inbox import Notification, NotificationKind
from app.domain.communication.push import (
    PushDevice,
    PushPlatform,
    announcement_push,
    for_lock_screen,
    push_token,
)
from app.domain.shared.errors import ValidationFailed

NOW = datetime(2026, 12, 13, 9, 0, tzinfo=UTC)
TOKEN = "ExponentPushToken[abcdefghij0123456789xy]"


def _note(kind: NotificationKind, link_type: str | None, title: str, body: str) -> Notification:
    return Notification.new(
        tenant_id=uuid4(),
        user_id=uuid4(),
        kind=kind,
        title=title,
        body=body,
        link_type=link_type,
        link_id=uuid4(),
        now=NOW,
    )


@pytest.mark.parametrize(
    "token",
    [TOKEN, "ExpoPushToken[A_b-C0123456789]", f"  {TOKEN}  "],
)
def test_expo_tokens_are_accepted(token: str) -> None:
    assert push_token(token) == token.strip()


@pytest.mark.parametrize(
    "token",
    [
        "",
        "abc",
        "ExponentPushToken[]",
        "ExponentPushToken[short]",
        "fcm:abc",
        "ExponentPushToken[a b c d e f g h]",
    ],
)
def test_anything_else_is_refused(token: str) -> None:
    with pytest.raises(ValidationFailed) as err:
        push_token(token)
    assert err.value.code == "push_token_invalid"


def test_registering_a_phone_checks_every_field() -> None:
    device = PushDevice.register(
        tenant_id=uuid4(),
        user_id=uuid4(),
        session_family=uuid4(),
        token=TOKEN,
        platform="ios",
        app_version=" 1.2.0 ",
        locale="en-NG",
        now=NOW,
    )
    assert device.platform is PushPlatform.IOS
    assert (device.app_version, device.locale) == ("1.2.0", "en-NG")
    assert device.created_at == device.last_seen_at == NOW
    common = {
        "tenant_id": uuid4(),
        "user_id": uuid4(),
        "session_family": uuid4(),
        "token": TOKEN,
        "now": NOW,
    }
    with pytest.raises(ValidationFailed):
        PushDevice.register(**common, platform="web", app_version=None, locale=None)
    with pytest.raises(ValidationFailed):
        PushDevice.register(**common, platform="android", app_version="1 2", locale=None)
    with pytest.raises(ValidationFailed):
        PushDevice.register(**common, platform="android", app_version=None, locale="English!")
    blank = PushDevice.register(**common, platform="android", app_version="", locale=" ")
    assert (blank.app_version, blank.locale) == (None, None)


def test_ordinary_notices_show_as_written() -> None:
    note = _note(NotificationKind.GENERAL, "report_card", "Report card ready", "Ada's term report")
    shown = for_lock_screen(note, "Bright Academy")
    assert (shown.title, shown.body) == ("Report card ready", "Ada's term report")
    assert (shown.link_type, shown.link_id) == ("report_card", note.link_id)
    assert not shown.urgent


@pytest.mark.parametrize("link_type", ["clinic_visit", "safeguarding_concern"])
def test_health_and_safeguarding_stay_off_the_lock_screen(link_type: str) -> None:
    note = _note(NotificationKind.GENERAL, link_type, "Ada visited the clinic", "Fever, 38.5")
    shown = for_lock_screen(note, "Bright Academy")
    assert "Ada" not in shown.title + shown.body
    assert "38.5" not in shown.body
    assert shown.title == "Message from Bright Academy"
    assert shown.link_type == link_type  # the app still opens the right screen after sign-in
    assert shown.urgent is (link_type == "safeguarding_concern")


def test_messages_and_payslips_hide_their_content() -> None:
    message = for_lock_screen(
        _note(NotificationKind.MESSAGE, "conversation", "New message from Mrs Ade", "Ada was..."),
        "Bright Academy",
    )
    assert message.title == "New message from Mrs Ade"
    assert "Ada was" not in message.body
    payslip = for_lock_screen(
        _note(NotificationKind.PAYSLIP, None, "Your payslip is ready", "Net pay 250,000"),
        "Bright Academy",
    )
    assert "250,000" not in payslip.body


def test_announcements_show_the_school_and_title() -> None:
    aid = uuid4()
    normal = announcement_push(
        announcement_id=aid, title="Mid-term break", school="Bright Academy", urgent=False
    )
    assert (normal.title, normal.body, normal.link_type) == (
        "Bright Academy",
        "Mid-term break",
        "announcement",
    )
    urgent = announcement_push(
        announcement_id=aid, title="Flooding", school="Bright Academy", urgent=True
    )
    assert urgent.title == "URGENT: Bright Academy"
    assert urgent.urgent
