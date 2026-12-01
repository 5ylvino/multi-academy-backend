"""Two-step verification: authenticator app plus recovery codes, for both realms.

Sign-in becomes two steps. A correct password returns a short-lived, single-use challenge
instead of a session; the session is issued only after a valid second factor. Owner-console
staff always need it. In a school it is required for the director, school admin, bursar and IT
admin (people who hold money, everyone's records or the settings) and optional for everyone
else. Someone who needs it but has no factor yet is sent through enrolment first, so no such
session ever exists without MFA.

Lockout: a wrong second-factor code counts as a failed sign-in, and a correct password alone
does not reset the counter, so a stolen password can't be used to guess codes indefinitely.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any
from uuid import UUID

from app.domain.identity import totp
from app.domain.identity.mfa import (
    RECOVERY_ALPHABET,
    RECOVERY_CODE_COUNT,
    TotpFactor,
    looks_like_recovery_code,
    normalise_recovery_code,
    school_mfa_required,
)
from app.domain.identity.repositories import MfaRepository
from app.domain.identity.roles import Realm
from app.domain.identity.user import LoginPolicy, UserAccount
from app.domain.shared.errors import (
    AuthenticationFailed,
    Conflict,
    InvalidStateTransition,
    NotFound,
    PermissionDenied,
    TenantUnavailable,
)
from app.domain.shared.value_objects import EmailAddress
from app.use_cases.identity import sign_in_audit
from app.use_cases.identity.revocations import SessionRevocations
from app.use_cases.identity.session_issuer import ClientInfo, IssuedSession, SessionIssuer
from app.use_cases.shared.ports import (
    AuditEntry,
    Cache,
    Clock,
    RateLimiter,
    Scope,
    SecretBox,
    SecretGenerator,
    SecretHasher,
    UnitOfWork,
    UnitOfWorkFactory,
)
from app.use_cases.shared.principal import Principal

CHALLENGE_TTL_SECONDS = 300
MAX_CHALLENGE_ATTEMPTS = 5
SECRET_BYTES = 20  # 160 bits, the RFC 4226 recommendation
_BAD_CODE = "That code didn't work. Check your authenticator app and try again."
_BAD_CHALLENGE = "Your sign-in expired. Sign in again."


class ChallengePurpose(StrEnum):
    VERIFY = "verify"
    ENROL = "enrol"


@dataclass(frozen=True, slots=True)
class MfaChallenge:
    purpose: ChallengePurpose
    token: str
    expires_in: int


@dataclass(frozen=True, slots=True)
class _ChallengeState:
    key: str
    user_id: UUID
    purpose: ChallengePurpose
    attempts: int
    realm: Realm
    tenant_id: UUID | None

    def body(self, attempts: int) -> dict[str, Any]:
        return {
            "user_id": str(self.user_id),
            "purpose": self.purpose.value,
            "attempts": attempts,
            "realm": self.realm.value,
            "tenant_id": str(self.tenant_id) if self.tenant_id else None,
        }


class MfaChallenges:
    """Short-lived challenges in the cache, keyed by the HMAC of the token (never the token)."""

    def __init__(self, *, cache: Cache, secrets: SecretGenerator, secret_hasher: SecretHasher):
        self._cache = cache
        self._secrets = secrets
        self._hasher = secret_hasher

    def _key(self, token: str) -> str:
        return f"mfa:challenge:{self._hasher.hash(token)}"

    async def open(
        self,
        user_id: UUID,
        purpose: ChallengePurpose,
        *,
        realm: Realm = Realm.PLATFORM,
        tenant_id: UUID | None = None,
    ) -> MfaChallenge:
        token = self._secrets.token()
        state = _ChallengeState(
            key=self._key(token),
            user_id=user_id,
            purpose=purpose,
            attempts=0,
            realm=realm,
            tenant_id=tenant_id,
        )
        await self._cache.set_json(state.key, state.body(0), CHALLENGE_TTL_SECONDS)
        return MfaChallenge(purpose=purpose, token=token, expires_in=CHALLENGE_TTL_SECONDS)

    async def load(
        self, token: str, purpose: ChallengePurpose, realm: Realm = Realm.PLATFORM
    ) -> _ChallengeState:
        key = self._key(token)
        raw: dict[str, Any] | None = await self._cache.get_json(key)
        if (
            not raw
            or raw.get("purpose") != purpose.value
            or raw.get("realm", Realm.PLATFORM.value) != realm.value
        ):
            raise AuthenticationFailed(_BAD_CHALLENGE, code="mfa_challenge_invalid")
        tenant = raw.get("tenant_id")
        return _ChallengeState(
            key=key,
            user_id=UUID(str(raw["user_id"])),
            purpose=purpose,
            attempts=int(raw.get("attempts", 0)),
            realm=realm,
            tenant_id=UUID(str(tenant)) if tenant else None,
        )

    async def failed(self, state: _ChallengeState) -> None:
        attempts = state.attempts + 1
        if attempts >= MAX_CHALLENGE_ATTEMPTS:
            await self._cache.delete(state.key)
            return
        await self._cache.set_json(state.key, state.body(attempts), CHALLENGE_TTL_SECONDS)

    async def close(self, state: _ChallengeState) -> None:
        await self._cache.delete(state.key)


def _audit(action: str, user: UserAccount, actor_id: UUID | None, **meta: Any) -> AuditEntry:
    school = user.realm is Realm.SCHOOL
    return AuditEntry(
        action=action,
        actor_id=actor_id,
        actor_realm=Realm.SCHOOL if school and actor_id is not None else Realm.PLATFORM,
        tenant_id=user.tenant_id,
        target_type="user" if school else "platform_user",
        target_id=str(user.id),
        metadata=meta,
    )


def mfa_required(user: UserAccount) -> bool:
    """Whether this account must use a second factor to sign in."""
    if user.realm is Realm.PLATFORM:
        return True
    return user.mfa_enabled or school_mfa_required(user.roles)


class MfaUseCase:
    def __init__(
        self,
        *,
        uow_factory: UnitOfWorkFactory,
        challenges: MfaChallenges,
        box: SecretBox,
        secrets: SecretGenerator,
        secret_hasher: SecretHasher,
        issuer: SessionIssuer,
        limiter: RateLimiter,
        clock: Clock,
        policy: LoginPolicy,
        totp_issuer: str,
        realm: Realm = Realm.PLATFORM,
    ) -> None:
        self._realm = realm
        self._uow_factory = uow_factory
        self._challenges = challenges
        self._box = box
        self._secrets = secrets
        self._secret_hasher = secret_hasher
        self._issuer = issuer
        self._limiter = limiter
        self._clock = clock
        self._policy = policy
        self._totp_issuer = totp_issuer

    def _scope(self, tenant_id: UUID | None) -> Scope:
        if self._realm is Realm.SCHOOL:
            if tenant_id is None:
                raise AuthenticationFailed(_BAD_CHALLENGE, code="mfa_challenge_invalid")
            return Scope.tenant(tenant_id)
        return Scope.platform_wide()

    def _factors(self, uow: UnitOfWork) -> MfaRepository:
        return uow.school_mfa if self._realm is Realm.SCHOOL else uow.mfa

    async def _user(
        self, uow: UnitOfWork, user_id: UUID, tenant_id: UUID | None = None
    ) -> UserAccount:
        user = await uow.users.get(user_id)
        if user is None or user.realm is not self._realm or user.tenant_id != tenant_id:
            raise AuthenticationFailed(_BAD_CHALLENGE, code="mfa_challenge_invalid")
        user.ensure_can_sign_in(self._clock.now())
        return user

    async def _config_version(self, uow: UnitOfWork, tenant_id: UUID | None) -> int | None:
        """For a school session: the school must still be open, and the token carries its
        settings version."""
        if tenant_id is None:
            return None
        tenant = await uow.tenants.get(tenant_id)
        if tenant is None or not tenant.is_serving:
            raise TenantUnavailable(
                "This school account is not available. Contact your school administrator.",
                details={"status": tenant.status.value if tenant else "unknown"},
            )
        return tenant.config_version

    async def _reject(
        self, uow: UnitOfWork, user: UserAccount, state: _ChallengeState | None
    ) -> AuthenticationFailed:
        user.record_failed_sign_in(self._clock.now(), self._policy)
        uow.track(user)
        await uow.users.save(user)
        uow.audit(sign_in_audit.sign_in_failed(user, reason="wrong_mfa_code"))
        await uow.commit()
        if state is not None:
            await self._challenges.failed(state)
        return AuthenticationFailed(_BAD_CODE, code="mfa_code_invalid")

    def _new_recovery_codes(self) -> tuple[list[str], list[str]]:
        codes = [
            self._secrets.code_from_alphabet(RECOVERY_ALPHABET, 10)
            for _ in range(RECOVERY_CODE_COUNT)
        ]
        shown = [f"{c[:5]}-{c[5:]}" for c in codes]
        return shown, [self._secret_hasher.hash(c) for c in codes]

    def _totp_step(self, factor: TotpFactor, code: str) -> int | None:
        secret = self._box.decrypt(factor.secret_ciphertext)
        return totp.matching_step(
            secret, code.strip(), self._clock.now(), after_step=factor.last_used_step
        )


# ---- sign-in, second step ----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class VerifyMfaCommand:
    challenge_token: str
    code: str
    client: ClientInfo


class VerifyMfaSignIn(MfaUseCase):
    """Finish sign-in with an authenticator code or a one-time recovery code."""

    async def __call__(self, cmd: VerifyMfaCommand) -> IssuedSession:
        await self._limiter.hit(f"mfa:ip:{cmd.client.ip_address}", limit=30, window_seconds=300)
        state = await self._challenges.load(
            cmd.challenge_token, ChallengePurpose.VERIFY, self._realm
        )
        async with self._uow_factory(self._scope(state.tenant_id)) as uow:
            user = await self._user(uow, state.user_id, state.tenant_id)
            config_version = await self._config_version(uow, state.tenant_id)
            factor = await self._factors(uow).get(user.id)
            if factor is None or not factor.confirmed:
                raise AuthenticationFailed(_BAD_CHALLENGE, code="mfa_challenge_invalid")

            used_recovery = False
            if looks_like_recovery_code(cmd.code):
                code_hash = self._secret_hasher.hash(normalise_recovery_code(cmd.code))
                if not factor.consume_recovery_code(code_hash):
                    raise await self._reject(uow, user, state)
                used_recovery = True
            else:
                step = self._totp_step(factor, cmd.code)
                if step is None:
                    raise await self._reject(uow, user, state)
                factor.use_step(step)

            await self._factors(uow).upsert(factor)
            user.record_successful_sign_in(self._clock.now())
            await uow.users.save(user)
            if used_recovery:
                uow.audit(
                    _audit(
                        "identity.mfa_recovery_code_used",
                        user,
                        user.id,
                        remaining=len(factor.recovery_code_hashes),
                    )
                )
            issued, _ = await self._issuer.issue(
                uow, user, client=cmd.client, tenant_config_version=config_version
            )
            uow.audit(
                sign_in_audit.signed_in(
                    user, method="password+recovery_code" if used_recovery else "password+totp"
                )
            )
            await uow.commit()
        await self._challenges.close(state)
        return issued


# ---- enrolment ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MfaSetup:
    secret: str
    otpauth_uri: str


class StartMfaEnrolment(MfaUseCase):
    """Create (or replace) an unconfirmed factor and return the secret for the app to scan."""

    async def __call__(self, challenge_token: str) -> MfaSetup:
        state = await self._challenges.load(challenge_token, ChallengePurpose.ENROL, self._realm)
        secret = self._secrets.random_bytes(SECRET_BYTES)
        async with self._uow_factory(self._scope(state.tenant_id)) as uow:
            user = await self._user(uow, state.user_id, state.tenant_id)
            existing = await self._factors(uow).get(user.id)
            if user.mfa_enabled or (existing is not None and existing.confirmed):
                raise Conflict("Two-step verification is already set up.", code="mfa_enabled")
            factor = TotpFactor.pending(
                user_id=user.id,
                secret_ciphertext=self._box.encrypt(secret),
                now=self._clock.now(),
            )
            await self._factors(uow).upsert(factor)
            # audit: not needed. An unconfirmed factor does nothing until confirmed (audited).
            await uow.commit()
        return MfaSetup(
            secret=totp.encode_secret(secret),
            otpauth_uri=totp.provisioning_uri(
                secret, account=_account_label(user), issuer=self._totp_issuer
            ),
        )


@dataclass(frozen=True, slots=True)
class ConfirmMfaCommand:
    challenge_token: str
    code: str
    client: ClientInfo


@dataclass(frozen=True, slots=True)
class MfaEnrolled:
    session: IssuedSession
    recovery_codes: list[str]


class ConfirmMfaEnrolment(MfaUseCase):
    """Prove the app is set up with a first code; turn MFA on and sign in."""

    async def __call__(self, cmd: ConfirmMfaCommand) -> MfaEnrolled:
        await self._limiter.hit(f"mfa:ip:{cmd.client.ip_address}", limit=30, window_seconds=300)
        state = await self._challenges.load(
            cmd.challenge_token, ChallengePurpose.ENROL, self._realm
        )
        async with self._uow_factory(self._scope(state.tenant_id)) as uow:
            user = await self._user(uow, state.user_id, state.tenant_id)
            config_version = await self._config_version(uow, state.tenant_id)
            factor = await self._factors(uow).get(user.id)
            if factor is None:
                raise InvalidStateTransition(
                    "Start setting up two-step verification first.", code="mfa_not_started"
                )
            step = self._totp_step(factor, cmd.code)
            if step is None:
                raise await self._reject(uow, user, state)
            shown, hashes = self._new_recovery_codes()
            factor.confirm(step=step, now=self._clock.now(), recovery_code_hashes=hashes)
            await self._factors(uow).upsert(factor)
            user.enable_mfa()
            user.record_successful_sign_in(self._clock.now())
            await uow.users.save(user)
            uow.audit(_audit("identity.mfa_enrolled", user, user.id, method="totp"))
            uow.audit(sign_in_audit.signed_in(user, method="password+totp"))
            issued, _ = await self._issuer.issue(
                uow, user, client=cmd.client, tenant_config_version=config_version
            )
            await uow.commit()
        await self._challenges.close(state)
        return MfaEnrolled(session=issued, recovery_codes=shown)


# ---- signed-in management ----------------------------------------------------------------


class RegenerateRecoveryCodes(MfaUseCase):
    """Replace every recovery code. Needs a current authenticator code, not just a session."""

    async def __call__(self, actor: Principal, code: str) -> list[str]:
        actor.require_realm(self._realm)
        await self._limiter.hit(f"mfa:user:{actor.user_id}", limit=10, window_seconds=300)
        async with self._uow_factory(self._scope(actor.tenant_id)) as uow:
            user = await self._user(uow, actor.user_id, actor.tenant_id)
            factor = await self._factors(uow).get(user.id)
            if factor is None or not factor.confirmed:
                raise InvalidStateTransition("Two-step verification is not set up.")
            step = self._totp_step(factor, code)
            if step is None:
                raise await self._reject(uow, user, None)
            factor.use_step(step)
            shown, hashes = self._new_recovery_codes()
            factor.replace_recovery_codes(hashes)
            await self._factors(uow).upsert(factor)
            uow.audit(_audit("identity.mfa_recovery_codes_regenerated", user, user.id))
            await uow.commit()
        return shown


class FindPlatformUserId:
    """Operator lookup for the CLI. Not exposed over HTTP."""

    def __init__(self, *, uow_factory: UnitOfWorkFactory) -> None:
        self._uow_factory = uow_factory

    async def __call__(self, email: str) -> UUID:
        async with self._uow_factory(Scope.platform_wide(), read_only=True) as uow:
            user = await uow.users.get_platform_user_by_email(EmailAddress(email))
        if user is None:
            raise NotFound("No console user has that email.")
        return user.id


class ResetMfa:
    """Break-glass for a lost phone. Signs the person out everywhere; they set it up again (or,
    if it is optional for them, sign in with their password) next time.

    Nobody can reset their own factor this way, so a stolen session can't remove MFA.
    ``actor=None`` is the operator CLI, which runs with database access on the server.
    """

    def __init__(
        self,
        *,
        uow_factory: UnitOfWorkFactory,
        clock: Clock,
        revocations: SessionRevocations,
        realm: Realm = Realm.PLATFORM,
    ) -> None:
        self._uow_factory = uow_factory
        self._clock = clock
        self._revocations = revocations
        self._realm = realm

    async def __call__(self, actor: Principal | None, user_id: UUID) -> None:
        school = self._realm is Realm.SCHOOL
        if actor is not None:
            actor.require_realm(self._realm)
            actor.require("users:update" if school else "platform_users:write")
            if actor.user_id == user_id:
                raise PermissionDenied("Ask another administrator to reset your sign-in.")
        elif school:
            raise PermissionDenied("A school reset needs a signed-in administrator.")
        now = self._clock.now()
        scope = Scope.tenant(actor.school_tenant_id) if school and actor else Scope.platform_wide()
        async with self._uow_factory(scope) as uow:
            user = await uow.users.get(user_id)
            if user is None or user.realm is not self._realm:
                raise NotFound("User not found.")
            await (uow.school_mfa if school else uow.mfa).delete(user.id)
            user.disable_mfa()
            await uow.users.save(user)
            revoked = await uow.sessions.revoke_all_for_user(user.id, now)
            uow.audit(
                _audit(
                    "identity.mfa_reset",
                    user,
                    actor.user_id if actor else None,
                    sessions_revoked=len(revoked),
                    via="cli" if actor is None else ("school" if school else "console"),
                )
            )
            await uow.commit()
        await self._revocations.revoke(revoked)


# ---- optional two-step verification for school users, set up while signed in ------------


class StartMfaSetup(MfaUseCase):
    """A school user turns two-step verification on from their account settings."""

    async def __call__(self, actor: Principal) -> MfaSetup:
        actor.require_realm(Realm.SCHOOL)
        secret = self._secrets.random_bytes(SECRET_BYTES)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            user = await self._user(uow, actor.user_id, actor.tenant_id)
            existing = await uow.school_mfa.get(user.id)
            if user.mfa_enabled or (existing is not None and existing.confirmed):
                raise Conflict("Two-step verification is already set up.", code="mfa_enabled")
            await uow.school_mfa.upsert(
                TotpFactor.pending(
                    user_id=user.id,
                    secret_ciphertext=self._box.encrypt(secret),
                    now=self._clock.now(),
                )
            )
            # audit: not needed. An unconfirmed factor does nothing until confirmed (audited).
            await uow.commit()
        return MfaSetup(
            secret=totp.encode_secret(secret),
            otpauth_uri=totp.provisioning_uri(
                secret, account=_account_label(user), issuer=self._totp_issuer
            ),
        )


class ConfirmMfaSetup(MfaUseCase):
    """Prove the app works with a first code; MFA is on from the next sign-in."""

    async def __call__(self, actor: Principal, code: str) -> list[str]:
        actor.require_realm(Realm.SCHOOL)
        await self._limiter.hit(f"mfa:user:{actor.user_id}", limit=10, window_seconds=300)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            user = await self._user(uow, actor.user_id, actor.tenant_id)
            factor = await uow.school_mfa.get(user.id)
            if factor is None:
                raise InvalidStateTransition(
                    "Start setting up two-step verification first.", code="mfa_not_started"
                )
            if factor.confirmed:
                raise Conflict("Two-step verification is already set up.", code="mfa_enabled")
            step = self._totp_step(factor, code)
            if step is None:
                raise await self._reject(uow, user, None)
            shown, hashes = self._new_recovery_codes()
            factor.confirm(step=step, now=self._clock.now(), recovery_code_hashes=hashes)
            await uow.school_mfa.upsert(factor)
            user.enable_mfa()
            await uow.users.save(user)
            uow.audit(_audit("identity.mfa_enrolled", user, user.id, method="totp"))
            await uow.commit()
        return shown


class DisableMfa(MfaUseCase):
    """Turn optional two-step verification off, with a current code. Not for the roles that
    must keep it."""

    async def __call__(self, actor: Principal, code: str) -> None:
        actor.require_realm(Realm.SCHOOL)
        await self._limiter.hit(f"mfa:user:{actor.user_id}", limit=10, window_seconds=300)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            user = await self._user(uow, actor.user_id, actor.tenant_id)
            if school_mfa_required(user.roles):
                raise PermissionDenied(
                    "Your role needs two-step verification, so it can't be turned off.",
                    code="mfa_required",
                )
            factor = await uow.school_mfa.get(user.id)
            if factor is None or not factor.confirmed:
                raise InvalidStateTransition("Two-step verification is not set up.")
            if self._totp_step(factor, code) is None:
                raise await self._reject(uow, user, None)
            await uow.school_mfa.delete(user.id)
            user.disable_mfa()
            await uow.users.save(user)
            uow.audit(_audit("identity.mfa_disabled", user, user.id))
            await uow.commit()


def _account_label(user: UserAccount) -> str:
    """How the account is named in the authenticator app."""
    return user.email.value if user.email else user.full_name
