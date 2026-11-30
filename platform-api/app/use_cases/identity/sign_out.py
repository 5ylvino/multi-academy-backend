"""Sign out: revoke the whole session family of a refresh token."""

from __future__ import annotations

from dataclasses import dataclass

from app.use_cases.identity.revocations import SessionRevocations
from app.use_cases.shared import audit
from app.use_cases.shared.ports import Clock, Scope, SecretHasher, UnitOfWorkFactory


@dataclass(frozen=True, slots=True)
class SignOutCommand:
    refresh_token: str


class SignOut:
    def __init__(
        self,
        *,
        uow_factory: UnitOfWorkFactory,
        secret_hasher: SecretHasher,
        clock: Clock,
        revocations: SessionRevocations,
    ) -> None:
        self._uow_factory = uow_factory
        self._secret_hasher = secret_hasher
        self._clock = clock
        self._revocations = revocations

    async def __call__(self, cmd: SignOutCommand) -> None:
        async with self._uow_factory(Scope.registry()) as uow:
            session = await uow.sessions.get_by_token_hash(
                self._secret_hasher.hash(cmd.refresh_token)
            )
            if session is None:
                return  # Signing out twice is not an error.
            await uow.sessions.revoke_family(session.family_id, self._clock.now())
            if session.tenant_id is not None:
                await uow.enter_tenant(session.tenant_id)
            uow.audit(
                audit.system(
                    "identity.signed_out",
                    target_type="user",
                    target_id=session.user_id,
                    tenant_id=session.tenant_id,
                    actor_id=session.user_id,
                    actor_realm=session.realm,
                )
            )
            await uow.commit()
        await self._revocations.revoke([session.family_id])
