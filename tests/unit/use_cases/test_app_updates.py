"""Who may publish app updates: nobody until the server is set up, then only with the token."""

from __future__ import annotations

from typing import Any

import pytest

from app.domain.shared.errors import AuthenticationFailed, FeatureDisabled, RateLimited
from app.infrastructure.security.update_signatures import CertificateSignatureVerifier
from app.use_cases.app_updates.updates import AppUpdates
from tests.fakes.update_signing import signing_key

TOKEN = "p" * 48


class _Limiter:
    def __init__(self, limit: int = 1000) -> None:
        self.hits: list[str] = []
        self.limit = limit

    async def hit(self, key: str, *, limit: int, window_seconds: int) -> None:
        self.hits.append(key)
        if len(self.hits) > self.limit:
            raise RateLimited("Slow down.")


def _updates(*, token: str | None, cert: str | None, limiter: _Limiter | None = None) -> AppUpdates:
    unused: Any = None
    return AppUpdates(
        uow_factory=unused,
        clock=unused,
        store=unused,
        cache=unused,
        limiter=limiter or _Limiter(),
        verifier=CertificateSignatureVerifier(cert),
        publish_token=token,
    )


@pytest.mark.parametrize(("token", "cert"), [(None, None), (TOKEN, None), (None, "cert")])
async def test_publishing_is_off_until_token_and_certificate_are_set(
    token: str | None, cert: str | None
) -> None:
    pem = signing_key().certificate_pem if cert else None
    with pytest.raises(FeatureDisabled) as err:
        await _updates(token=token, cert=pem).authorize(TOKEN, client_ip="1.2.3.4")
    assert err.value.code == "updates_not_set_up"


async def test_only_the_token_publishes() -> None:
    limiter = _Limiter()
    updates = _updates(token=TOKEN, cert=signing_key().certificate_pem, limiter=limiter)
    await updates.authorize(TOKEN, client_ip="1.2.3.4")
    for bad in (None, "", TOKEN[:-1], TOKEN + "x"):
        with pytest.raises(AuthenticationFailed):
            await updates.authorize(bad, client_ip="1.2.3.4")
    assert limiter.hits[0] == "app-updates:publish:1.2.3.4"


async def test_guessing_is_rate_limited() -> None:
    updates = _updates(token=TOKEN, cert=signing_key().certificate_pem, limiter=_Limiter(2))
    for _ in range(2):
        with pytest.raises(AuthenticationFailed):
            await updates.authorize("guess", client_ip=None)
    with pytest.raises(RateLimited):
        await updates.authorize("guess", client_ip=None)
