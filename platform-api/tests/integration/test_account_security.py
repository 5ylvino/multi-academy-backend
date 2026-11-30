"""Account security: school two-step verification, forgotten and changed passwords, devices,
and access tokens that stop working the moment their session ends."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from app.infrastructure.container import Container
from tests.integration.conftest import Mailbox
from tests.integration.helpers import (
    ADMIN_PASSWORD,
    SCHOOL_MFA,
    bearer,
    code_for,
    create_platform_user,
    enrol_mfa,
    finish_school_auth,
    platform_sign_in,
    register_and_verify,
    secret_from_setup,
)
from tests.integration.test_finance_flows import PASSWORD, _member

pytestmark = pytest.mark.integration

AUTH = "/api/v1/auth"
NEW_PASSWORD = "Brand-New-Passphrase-77"


async def _sign_in(client: httpx.AsyncClient, slug: str, email: str, password: str) -> Any:
    return await client.post(
        f"{AUTH}/sign-in", json={"school": slug, "email": email, "password": password}
    )


async def test_required_and_optional_two_step_verification(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox
) -> None:
    # The director set it up during email verification, so sign-in asks for a code.
    d = await register_and_verify(client, container, mailbox, slug="safe", email="h@safe.ng")
    challenge = (await _sign_in(client, "safe", "h@safe.ng", ADMIN_PASSWORD)).json()
    assert challenge["next_step"] == "verify"
    wrong = await client.post(
        f"{AUTH}/mfa/verify",
        json={"challenge_token": challenge["challenge_token"], "code": "000000"},
    )
    assert wrong.json()["code"] == "mfa_code_invalid"
    # Another realm's endpoint refuses a school challenge.
    console = await client.post(
        "/api/v1/platform/auth/mfa/verify",
        json={"challenge_token": challenge["challenge_token"], "code": "000000"},
    )
    assert console.json()["code"] == "mfa_challenge_invalid"
    session = await finish_school_auth(client, challenge, "h@safe.ng")
    assert (await client.get(f"{AUTH}/me", headers=bearer(session))).status_code == 200

    # A bursar must set it up when accepting the invite.
    r = await client.post(
        "/api/v1/users",
        headers=bearer(d),
        json={"email": "b@safe.ng", "full_name": "Bisi Bursar", "roles": ["bursar"]},
    )
    assert r.status_code == 201, r.text
    await container.outbox.run_once()
    accepted = await client.post(
        "/api/v1/schools/safe/invites/accept",
        json={"token": mailbox.last_invite_token("b@safe.ng"), "password": PASSWORD},
    )
    assert accepted.json()["next_step"] == "enrol"
    bursar = await finish_school_auth(client, accepted.json(), "b@safe.ng")
    off = await client.post(
        f"{AUTH}/mfa/disable",
        headers=bearer(bursar),
        json={"code": code_for(SCHOOL_MFA["b@safe.ng"])},
    )
    assert off.json()["code"] == "mfa_required"

    # A teacher signs in with a password only, until they turn it on themselves.
    teacher = await _member(
        client,
        container,
        mailbox,
        d,
        slug="safe",
        email="t@safe.ng",
        role="class_teacher",
        name="Tunde Teacher",
    )
    assert "access_token" in teacher
    setup = await client.post(f"{AUTH}/mfa/setup", headers=bearer(teacher))
    assert setup.status_code == 200, setup.text
    secret = secret_from_setup(setup.json())
    confirmed = await client.post(
        f"{AUTH}/mfa/setup/confirm", headers=bearer(teacher), json={"code": code_for(secret)}
    )
    assert confirmed.status_code == 200, confirmed.text
    codes = confirmed.json()["recovery_codes"]
    assert len(codes) == 10
    again = (await _sign_in(client, "safe", "t@safe.ng", PASSWORD)).json()
    assert again["next_step"] == "verify"
    # A recovery code works once.
    used = await client.post(
        f"{AUTH}/mfa/verify", json={"challenge_token": again["challenge_token"], "code": codes[0]}
    )
    assert used.status_code == 200, used.text
    retry = (await _sign_in(client, "safe", "t@safe.ng", PASSWORD)).json()
    reused = await client.post(
        f"{AUTH}/mfa/verify", json={"challenge_token": retry["challenge_token"], "code": codes[0]}
    )
    assert reused.json()["code"] == "mfa_code_invalid"
    off = await client.post(
        f"{AUTH}/mfa/disable", headers=bearer(teacher), json={"code": code_for(secret, offset=1)}
    )
    assert off.status_code == 204, off.text
    assert "access_token" in (await _sign_in(client, "safe", "t@safe.ng", PASSWORD)).json()

    # Lost phone: the director resets the bursar, whose sessions end at once.
    me = (await client.get(f"{AUTH}/me", headers=bearer(bursar))).json()
    mine = await client.post(f"/api/v1/users/{session['user_id']}/mfa/reset", headers=bearer(d))
    assert mine.status_code == 403
    reset = await client.post(f"/api/v1/users/{me['id']}/mfa/reset", headers=bearer(d))
    assert reset.status_code == 204, reset.text
    ended = await client.get(f"{AUTH}/me", headers=bearer(bursar))
    assert ended.json()["code"] == "session_ended"
    refreshed = await client.post(
        f"{AUTH}/refresh", json={"refresh_token": bursar["refresh_token"]}
    )
    assert refreshed.status_code == 401
    assert (await _sign_in(client, "safe", "b@safe.ng", PASSWORD)).json()["next_step"] == "enrol"

    audit = await client.get(
        "/api/v1/audit-events", headers=bearer(d), params={"action": "identity.mfa_reset"}
    )
    assert audit.status_code == 200, audit.text
    assert len(audit.json()["items"]) == 1


async def test_forgotten_password(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox
) -> None:
    d = await register_and_verify(client, container, mailbox, slug="forgot", email="h@forgot.ng")
    teacher = await _member(
        client,
        container,
        mailbox,
        d,
        slug="forgot",
        email="t@forgot.ng",
        role="class_teacher",
        name="Tunde Teacher",
    )

    async def forgot(email: str) -> None:
        r = await client.post(f"{AUTH}/password/forgot", json={"school": "forgot", "email": email})
        assert r.status_code == 202, r.text
        await container.outbox.run_once()

    # Unknown emails get the same answer, and no email.
    await forgot("nobody@forgot.ng")
    assert mailbox.sent("identity.password_reset_requested", "nobody@forgot.ng") == 0
    await forgot("t@forgot.ng")
    first = mailbox.last_reset_token("t@forgot.ng")
    await forgot("t@forgot.ng")
    second = mailbox.last_reset_token("t@forgot.ng")

    async def reset(token: str, password: str) -> Any:
        return await client.post(
            f"{AUTH}/password/reset", json={"token": token, "password": password}
        )

    # Only the newest link works.
    assert (await reset(first, NEW_PASSWORD)).json()["code"] == "reset_link_invalid"
    assert (await reset(second, "password123")).status_code == 422
    assert (await reset(second, PASSWORD)).status_code == 422  # same as before
    assert (await reset(second, NEW_PASSWORD)).status_code == 204
    assert (await reset(second, NEW_PASSWORD + "x")).json()["code"] == "reset_link_invalid"
    # The platform's reset endpoint doesn't take a school link.
    await forgot("t@forgot.ng")
    school_link = mailbox.last_reset_token("t@forgot.ng")
    platform = await client.post(
        "/api/v1/platform/auth/password/reset",
        json={"token": school_link, "password": NEW_PASSWORD + "y"},
    )
    assert platform.json()["code"] == "reset_link_invalid"

    # Every old session ended; the old password no longer works.
    assert (await client.get(f"{AUTH}/me", headers=bearer(teacher))).json()["code"] == (
        "session_ended"
    )
    assert (await _sign_in(client, "forgot", "t@forgot.ng", PASSWORD)).status_code == 401
    assert "access_token" in (await _sign_in(client, "forgot", "t@forgot.ng", NEW_PASSWORD)).json()
    await container.outbox.run_once()
    assert mailbox.sent("identity.password_changed", "t@forgot.ng") == 1

    # A reset never skips the director's second step.
    await forgot("h@forgot.ng")
    assert (await reset(mailbox.last_reset_token("h@forgot.ng"), NEW_PASSWORD)).status_code == 204
    after = await _sign_in(client, "forgot", "h@forgot.ng", NEW_PASSWORD)
    assert after.json()["next_step"] == "verify"


async def test_change_password_and_devices(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox
) -> None:
    d = await register_and_verify(client, container, mailbox, slug="devices", email="h@devices.ng")
    laptop = await _member(
        client,
        container,
        mailbox,
        d,
        slug="devices",
        email="t@devices.ng",
        role="class_teacher",
        name="Tunde Teacher",
    )
    phone = (await _sign_in(client, "devices", "t@devices.ng", PASSWORD)).json()
    tablet = (await _sign_in(client, "devices", "t@devices.ng", PASSWORD)).json()

    listed = (await client.get(f"{AUTH}/devices", headers=bearer(phone))).json()
    assert len(listed) == 3
    assert [x["current"] for x in listed].count(True) == 1
    current = next(x for x in listed if x["current"])

    # Sign out one device: its access token stops working now, not in 15 minutes.
    other = next(x for x in listed if not x["current"])
    out = await client.delete(f"{AUTH}/devices/{other['id']}", headers=bearer(phone))
    assert out.status_code == 204
    gone = await client.delete(f"{AUTH}/devices/{other['id']}", headers=bearer(phone))
    assert gone.status_code == 404
    still = [x["id"] for x in (await client.get(f"{AUTH}/devices", headers=bearer(phone))).json()]
    assert current["id"] in still
    assert other["id"] not in still
    ended = [
        s
        for s in (laptop, tablet)
        if (await client.get(f"{AUTH}/me", headers=bearer(s))).status_code == 401
    ]
    assert len(ended) == 1

    # Someone else's device can't be signed out.
    director_devices = (await client.get(f"{AUTH}/devices", headers=bearer(d))).json()
    theirs = await client.delete(
        f"{AUTH}/devices/{director_devices[0]['id']}", headers=bearer(phone)
    )
    assert theirs.status_code == 404

    # Change password: wrong current password refused; others signed out; this one stays.
    wrong = await client.post(
        f"{AUTH}/password",
        headers=bearer(phone),
        json={"current_password": "not-my-password", "new_password": NEW_PASSWORD},
    )
    assert wrong.json()["code"] == "wrong_password"
    changed = await client.post(
        f"{AUTH}/password",
        headers=bearer(phone),
        json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
    )
    assert changed.status_code == 200, changed.text
    assert changed.json() == {"other_devices_signed_out": 1}
    assert (await client.get(f"{AUTH}/me", headers=bearer(phone))).status_code == 200
    for s in (laptop, tablet):
        assert (await client.get(f"{AUTH}/me", headers=bearer(s))).status_code == 401
    await container.outbox.run_once()
    assert mailbox.sent("identity.password_changed", "t@devices.ng") == 1

    # Sign out everywhere else.
    again = (await _sign_in(client, "devices", "t@devices.ng", NEW_PASSWORD)).json()
    others = await client.post(f"{AUTH}/devices/sign-out-others", headers=bearer(phone))
    assert others.json() == {"other_devices_signed_out": 1}
    assert (await client.get(f"{AUTH}/me", headers=bearer(again))).status_code == 401
    # Sign-out of this device works the same way.
    await client.post(f"{AUTH}/sign-out", json={"refresh_token": phone["refresh_token"]})
    assert (await client.get(f"{AUTH}/me", headers=bearer(phone))).json()["code"] == (
        "session_ended"
    )


async def test_console_password_reset(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox
) -> None:
    email = await create_platform_user(container, ["support_agent"])
    session = (await enrol_mfa(client, await platform_sign_in(client, email)))["session"]
    r = await client.post("/api/v1/platform/auth/password/forgot", json={"email": email})
    assert r.status_code == 202
    await container.outbox.run_once()
    token = mailbox.last_reset_token(email)
    school = await client.post(
        f"{AUTH}/password/reset", json={"token": token, "password": NEW_PASSWORD}
    )
    assert school.json()["code"] == "reset_link_invalid"
    done = await client.post(
        "/api/v1/platform/auth/password/reset", json={"token": token, "password": NEW_PASSWORD}
    )
    assert done.status_code == 204, done.text
    me = await client.get("/api/v1/platform/auth/me", headers=bearer(session))
    assert me.json()["code"] == "session_ended"
    # The console still needs the second factor after a reset.
    signin = await client.post(
        "/api/v1/platform/auth/sign-in", json={"email": email, "password": NEW_PASSWORD}
    )
    assert signin.json()["next_step"] == "verify"
    devices = await client.get("/api/v1/platform/auth/devices", headers=bearer(session))
    assert devices.status_code == 401


async def test_changing_and_closing_accounts(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox
) -> None:
    d = await register_and_verify(
        client, container, mailbox, slug="staffing", email="h@staffing.ng"
    )
    me = (await client.get(f"{AUTH}/me", headers=bearer(d))).json()
    teacher = await _member(
        client,
        container,
        mailbox,
        d,
        slug="staffing",
        email="t@staffing.ng",
        role="class_teacher",
        name="Tunde Teacher",
    )
    tid = (await client.get(f"{AUTH}/me", headers=bearer(teacher))).json()["id"]

    async def patch(user_id: str, body: dict[str, Any]) -> Any:
        return await client.patch(f"/api/v1/users/{user_id}", headers=bearer(d), json=body)

    # The owner can't take their own roles away, or close their own account.
    assert (await patch(me["id"], {"roles": ["bursar"]})).json()["code"] == "own_roles"
    closed = await client.post(f"/api/v1/users/{me['id']}/deactivate", headers=bearer(d), json={})
    assert closed.json()["code"] == "own_account"

    # A name change keeps the person signed in; a role change signs them out at once.
    renamed = await patch(tid, {"full_name": "Tunde  Bello"})
    assert renamed.json()["full_name"] == "Tunde Bello"
    assert (await client.get(f"{AUTH}/me", headers=bearer(teacher))).status_code == 200
    promoted = await patch(tid, {"roles": ["bursar"]})
    assert promoted.status_code == 200, promoted.text
    assert promoted.json()["roles"] == ["bursar"]
    assert (await client.get(f"{AUTH}/me", headers=bearer(teacher))).json()["code"] == (
        "session_ended"
    )
    # A bursar needs two-step verification, so the next sign-in sets it up.
    again = await _sign_in(client, "staffing", "t@staffing.ng", PASSWORD)
    assert again.json()["next_step"] == "enrol"
    bursar = await finish_school_auth(client, again.json(), "t@staffing.ng")

    # Closing an account: signed out now, can't sign in, records stay; reopening restores it.
    out = await client.post(
        f"/api/v1/users/{tid}/deactivate", headers=bearer(d), json={"reason": "Left the school"}
    )
    assert out.json()["status"] == "disabled"
    assert (await client.get(f"{AUTH}/me", headers=bearer(bursar))).status_code == 401
    assert (await _sign_in(client, "staffing", "t@staffing.ng", PASSWORD)).status_code == 401
    back = await client.post(f"/api/v1/users/{tid}/reactivate", headers=bearer(d))
    assert back.json()["status"] == "active"
    assert (await _sign_in(client, "staffing", "t@staffing.ng", PASSWORD)).json()[
        "next_step"
    ] == "verify"

    # A fresh invitation replaces the old link.
    invited = await client.post(
        "/api/v1/users",
        headers=bearer(d),
        json={"email": "p@staffing.ng", "full_name": "Pat Parent", "roles": ["parent"]},
    )
    pid = invited.json()["id"]
    await container.outbox.run_once()
    old = mailbox.last_invite_token("p@staffing.ng")
    resent = await client.post(f"/api/v1/users/{pid}/invite", headers=bearer(d))
    assert resent.status_code == 200, resent.text
    await container.outbox.run_once()
    new = mailbox.last_invite_token("p@staffing.ng")
    assert new != old
    stale = await client.post(
        "/api/v1/schools/staffing/invites/accept", json={"token": old, "password": PASSWORD}
    )
    assert stale.json()["code"] == "invite_expired"
    fresh = await client.post(
        "/api/v1/schools/staffing/invites/accept", json={"token": new, "password": PASSWORD}
    )
    assert "access_token" in fresh.json()
    twice = await client.post(f"/api/v1/users/{pid}/invite", headers=bearer(d))
    assert twice.json()["code"] == "invite_not_pending"
