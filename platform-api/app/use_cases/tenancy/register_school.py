"""Register a new school and its founding administrator.

The school starts in ``pending_verification``. A 6-digit code is emailed to the administrator;
verifying it starts the free trial and signs them in.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from app.domain.academics.grade_levels import DEFAULT_PRESET, parse_preset, plan_from_preset
from app.domain.identity.password_policy import validate_password
from app.domain.identity.roles import Realm, SchoolRole
from app.domain.identity.user import UserAccount, UserStatus
from app.domain.shared.errors import Conflict, ValidationFailed
from app.domain.shared.value_objects import EmailAddress, Slug
from app.domain.tenancy.events import VerificationCodeIssued
from app.domain.tenancy.tenant import Tenant
from app.domain.tenancy.verification import EmailVerification
from app.use_cases.academics.grade_levels import create_structure
from app.use_cases.academics.sections import check_service_roles
from app.use_cases.shared import audit
from app.use_cases.shared.ports import (
    Clock,
    PasswordHasher,
    RateLimiter,
    Scope,
    SecretGenerator,
    SecretHasher,
    UnitOfWorkFactory,
)

VERIFICATION_TTL = timedelta(minutes=30)


@dataclass(frozen=True, slots=True)
class RegisterSchoolCommand:
    school_name: str
    slug: str | None
    country_code: str
    admin_full_name: str
    admin_email: str
    admin_password: str
    client_ip: str | None
    timezone: str | None = None
    #: The level list to start from: ``nigeria`` (default), ``british`` or ``american``.
    structure: str = DEFAULT_PRESET.value
    #: The levels of that list the school teaches (all of them when None).
    levels: list[str] | None = None
    #: An explicit grouping: (name, level codes) per section. Overrides the preset's.
    sections: list[tuple[str, list[str]]] | None = None
    #: Service roles (bursar, nurse, guard, driver, office staff) the school runs per section.
    per_section_roles: list[str] | None = None


@dataclass(frozen=True, slots=True)
class RegisteredSchool:
    tenant_id: UUID
    slug: str
    status: str
    verification_expires_in: int


class RegisterSchool:
    def __init__(
        self,
        *,
        uow_factory: UnitOfWorkFactory,
        hasher: PasswordHasher,
        secret_hasher: SecretHasher,
        secrets: SecretGenerator,
        limiter: RateLimiter,
        clock: Clock,
        default_plan: str,
    ) -> None:
        self._uow_factory = uow_factory
        self._hasher = hasher
        self._secret_hasher = secret_hasher
        self._secrets = secrets
        self._limiter = limiter
        self._clock = clock
        self._default_plan = default_plan

    async def __call__(self, cmd: RegisterSchoolCommand) -> RegisteredSchool:
        await self._limiter.hit(f"register:ip:{cmd.client_ip}", limit=5, window_seconds=3600)
        email = EmailAddress(cmd.admin_email)
        validate_password(cmd.admin_password, email=email.value)
        slug = Slug(cmd.slug) if cmd.slug else Slug.from_name(cmd.school_name)
        preset = parse_preset(cmd.structure)
        plan_from_preset(preset, offered=cmd.levels, sections=cmd.sections)  # checks it early
        per_section = check_service_roles(cmd.per_section_roles or [])
        if not cmd.admin_full_name.strip():
            raise ValidationFailed(
                "Enter the administrator's name.", details={"field": "admin_full_name"}
            )

        password_hash = await self._hasher.hash(cmd.admin_password)
        now = self._clock.now()
        code = self._secrets.numeric_code(6)

        async with self._uow_factory(Scope.registry()) as uow:
            if await uow.tenants.slug_exists(slug):
                raise Conflict("That school link is taken. Try another.", details={"field": "slug"})
            tenant = Tenant.register(
                name=cmd.school_name,
                slug=slug,
                country_code=cmd.country_code,
                timezone=cmd.timezone,
                contact_email=email.value,
                plan_code=self._default_plan,
                now=now,
            )
            await uow.tenants.add(tenant)
            uow.track(tenant)

            await uow.enter_tenant(tenant.id)
            admin = UserAccount.create(
                realm=Realm.SCHOOL,
                tenant_id=tenant.id,
                email=email,
                full_name=cmd.admin_full_name,
                password_hash=password_hash,
                roles=frozenset({SchoolRole.DIRECTOR.value}),
                primary_owner=True,
                status=UserStatus.PENDING,
                now=now,
            )
            await uow.users.add(admin)
            uow.track(admin)
            await create_structure(
                uow,
                tenant_id=tenant.id,
                preset=preset,
                offered=cmd.levels,
                sections=cmd.sections,
                now=now,
            )
            await uow.sections.set_per_section_roles(per_section)

            verification = EmailVerification.issue(
                tenant_id=tenant.id,
                user_id=admin.id,
                code_hash=self._secret_hasher.hash(code),
                now=now,
                ttl=VERIFICATION_TTL,
            )
            await uow.verifications.add(verification)
            uow.publish(
                VerificationCodeIssued(
                    tenant_id=tenant.id, email=email.value, school_name=tenant.name, code=code
                )
            )
            uow.audit(
                audit.system(
                    "tenant.registered",
                    target_type="tenant",
                    target_id=tenant.id,
                    tenant_id=tenant.id,
                    actor_id=admin.id,
                    actor_realm=Realm.SCHOOL,
                    name=tenant.name,
                    slug=tenant.slug.value,
                    plan=self._default_plan,
                )
            )
            await uow.commit()

        return RegisteredSchool(
            tenant_id=tenant.id,
            slug=tenant.slug.value,
            status=tenant.status.value,
            verification_expires_in=int(VERIFICATION_TTL.total_seconds()),
        )
