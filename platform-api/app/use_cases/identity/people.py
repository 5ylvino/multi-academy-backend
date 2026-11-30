"""People's school records, and students who have no email address.

- Anyone sees their own record; parents see their children's; staff with ``users:read`` (or
  ``students:read`` for students) see the people in their part of the school.
- Staff with ``users:update`` change anyone's record; ``students:update`` covers students. People
  may change their own phone and address.
- ``users:create`` adds a student directly, with or without an email address. The school gets a
  one-time password to hand to the student; the admission number is typed or issued
  (``<year>/<number>``). Students sign in with their admission number or email.
- ``users:update`` resets a student's password the same way (staff and parents reset theirs by
  email). Their other sessions end at once.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from uuid import UUID

from app.domain.identity.profile import (
    Gender,
    PersonProfile,
    check_birthday,
    clean_admission_no,
    issued_admission_no,
    normalise_phone,
)
from app.domain.identity.roles import Realm, SchoolRole
from app.domain.identity.user import UserAccount, UserStatus
from app.domain.shared.errors import Conflict, NotFound, PermissionDenied, ValidationFailed
from app.domain.shared.value_objects import EmailAddress
from app.use_cases.academics.sections import ensure_student_in_scope
from app.use_cases.identity.guardians import is_guardian_or_self
from app.use_cases.identity.revocations import SessionRevocations
from app.use_cases.shared import audit
from app.use_cases.shared.ports import (
    Clock,
    PasswordHasher,
    Scope,
    SecretGenerator,
    UnitOfWork,
    UnitOfWorkFactory,
)
from app.use_cases.shared.principal import Principal

STUDENT = SchoolRole.STUDENT.value
#: No 0/O or 1/I/l, so a password read off a printed slip can't be mistyped.
_ALPHABET = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_TARGET = "school_user"
_UNSET = object()


@dataclass(frozen=True, slots=True)
class ProfileView:
    user_id: UUID
    full_name: str
    email: str | None
    roles: list[str]
    status: str
    admission_no: str | None
    gender: str | None
    date_of_birth: date | None
    phone: str | None
    address: str | None


@dataclass(frozen=True, slots=True)
class StudentCredentials:
    """Shown once: the school prints or reads it to the student."""

    student: ProfileView
    sign_in_with: str
    temporary_password: str


@dataclass(frozen=True, slots=True)
class ProfileChanges:
    """Only the fields given are changed; ``None`` clears a field."""

    full_name: str | None = None
    email: object = _UNSET  # str | None
    admission_no: object = _UNSET  # str | None
    gender: object = _UNSET  # Gender | None
    date_of_birth: object = _UNSET  # date | None
    phone: object = _UNSET  # str | None
    address: object = _UNSET  # str | None

    def given(self) -> set[str]:
        return {
            name
            for name in (
                "email",
                "admission_no",
                "gender",
                "date_of_birth",
                "phone",
                "address",
            )
            if getattr(self, name) is not _UNSET
        } | ({"full_name"} if self.full_name is not None else set())


SELF_EDITABLE = frozenset({"phone", "address"})


def _view(user: UserAccount, profile: PersonProfile | None) -> ProfileView:
    return ProfileView(
        user_id=user.id,
        full_name=user.full_name,
        email=user.email.value if user.email else None,
        roles=sorted(user.roles),
        status=user.status.value,
        admission_no=profile.admission_no if profile else None,
        gender=profile.gender.value if profile and profile.gender else None,
        date_of_birth=profile.date_of_birth if profile else None,
        phone=profile.phone if profile else None,
        address=profile.address if profile else None,
    )


class PeopleRecords:
    def __init__(
        self,
        *,
        uow_factory: UnitOfWorkFactory,
        clock: Clock,
        hasher: PasswordHasher,
        secrets: SecretGenerator,
        revocations: SessionRevocations,
    ) -> None:
        self._uow_factory = uow_factory
        self._clock = clock
        self._hasher = hasher
        self._secrets = secrets
        self._revocations = revocations

    def _password(self) -> str:
        raw = self._secrets.code_from_alphabet(_ALPHABET, 12)
        return f"{raw[:4]}-{raw[4:8]}-{raw[8:]}"

    @staticmethod
    async def _person(uow: UnitOfWork, user_id: UUID) -> UserAccount:
        user = await uow.users.get(user_id)
        if user is None or user.realm is not Realm.SCHOOL:
            raise NotFound("Person not found.")
        return user

    @staticmethod
    async def _may_manage(
        uow: UnitOfWork, actor: Principal, user: UserAccount, *, write: bool
    ) -> None:
        """Staff rights over someone else's record."""
        student = STUDENT in user.roles
        broad, narrow = (
            ("users:update", "students:update") if write else ("users:read", "students:read")
        )
        if not (actor.permissions.allows(broad) or (student and actor.permissions.allows(narrow))):
            raise PermissionDenied("You can't see or change this person's record.")
        if student:
            await ensure_student_in_scope(uow, actor, user.id)

    async def profile(self, actor: Principal, user_id: UUID) -> ProfileView:
        actor.require_realm(Realm.SCHOOL)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            user = await self._person(uow, user_id)
            own = actor.user_id == user.id or (
                STUDENT in user.roles and await is_guardian_or_self(uow, actor, user.id)
            )
            if not own:
                await self._may_manage(uow, actor, user, write=False)
            return _view(user, await uow.profiles.get(user.id))

    async def update(self, actor: Principal, user_id: UUID, changes: ProfileChanges) -> ProfileView:
        actor.require_realm(Realm.SCHOOL)
        fields = changes.given()
        if not fields:
            raise ValidationFailed("Nothing to change.")
        now = self._clock.now()
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            user = await self._person(uow, user_id)
            if actor.user_id == user.id and fields <= SELF_EDITABLE:
                pass
            else:
                await self._may_manage(uow, actor, user, write=True)
            profile = await uow.profiles.get(user.id) or PersonProfile(
                tenant_id=actor.school_tenant_id, user_id=user.id, updated_at=now
            )
            if "email" in fields:
                if user.roles != frozenset({STUDENT}):
                    raise PermissionDenied(
                        "Staff and parents keep the email they were invited with.",
                        code="email_locked",
                    )
                await self._set_email(uow, actor.school_tenant_id, user, changes.email)
            if changes.full_name is not None:
                user.rename(changes.full_name)
            if fields & {"email", "full_name"}:
                await uow.users.save(user)

            def pick(name: str) -> object:
                return getattr(changes, name) if name in fields else getattr(profile, name)

            admission = pick("admission_no")
            if admission is not None and STUDENT not in user.roles:
                raise ValidationFailed(
                    "Only students have admission numbers.", details={"field": "admission_no"}
                )
            if admission is None and user.email is None:
                raise ValidationFailed(
                    "A student without an email needs an admission number to sign in.",
                    details={"field": "admission_no"},
                )
            profile.update(
                admission_no=admission,  # type: ignore[arg-type]
                gender=pick("gender"),  # type: ignore[arg-type]
                date_of_birth=pick("date_of_birth"),  # type: ignore[arg-type]
                phone=pick("phone"),  # type: ignore[arg-type]
                address=pick("address"),  # type: ignore[arg-type]
                now=now,
            )
            await uow.profiles.save(profile)
            uow.audit(
                audit.by(
                    actor,
                    "people.record_changed",
                    target_type=_TARGET,
                    target_id=user.id,
                    fields=sorted(fields),
                )
            )
            await uow.commit()
            return _view(user, profile)

    @staticmethod
    async def _set_email(uow: UnitOfWork, tenant_id: UUID, user: UserAccount, raw: object) -> None:
        email = EmailAddress(str(raw)) if raw else None
        if email is not None and email != user.email:
            existing = await uow.users.get_school_user_by_email(tenant_id, email)
            if existing is not None and existing.id != user.id:
                raise Conflict(
                    "Someone at this school already uses this email.", details={"field": "email"}
                )
        user.change_email(email)

    async def add_student(
        self,
        actor: Principal,
        *,
        full_name: str,
        email: str | None,
        admission_no: str | None,
        gender: Gender | None,
        date_of_birth: date | None,
        phone: str | None,
    ) -> StudentCredentials:
        actor.require_realm(Realm.SCHOOL)
        actor.require("users:create")
        tenant_id = actor.school_tenant_id
        now = self._clock.now()
        address = EmailAddress(email) if email and email.strip() else None
        number = clean_admission_no(admission_no)
        check_birthday(date_of_birth, today=now.date())
        normalise_phone(phone)
        password = self._password()
        password_hash = await self._hasher.hash(password)
        async with self._uow_factory(Scope.tenant(tenant_id)) as uow:
            if address is not None and await uow.users.get_school_user_by_email(tenant_id, address):
                raise Conflict(
                    "Someone at this school already uses this email.", details={"field": "email"}
                )
            if number is None:
                year = now.year
                number = issued_admission_no(year, await uow.profiles.next_admission_number(year))
                while await uow.profiles.user_by_admission_no(number) is not None:
                    number = issued_admission_no(
                        year, await uow.profiles.next_admission_number(year)
                    )
            if not full_name.strip():
                raise ValidationFailed("Enter the student's name.", details={"field": "full_name"})
            user = UserAccount.create(
                realm=Realm.SCHOOL,
                tenant_id=tenant_id,
                email=address,
                full_name=" ".join(full_name.split()),
                password_hash=password_hash,
                roles=frozenset({STUDENT}),
                status=UserStatus.ACTIVE,
                now=now,
            )
            await uow.users.add(user)
            uow.track(user)
            profile = PersonProfile(tenant_id=tenant_id, user_id=user.id, updated_at=now)
            profile.update(
                admission_no=number,
                gender=gender,
                date_of_birth=date_of_birth,
                phone=phone,
                address=None,
                now=now,
            )
            await uow.profiles.save(profile)
            uow.audit(
                audit.by(
                    actor,
                    "people.student_added",
                    target_type=_TARGET,
                    target_id=user.id,
                    admission_no=number,
                    with_email=address is not None,
                )
            )
            await uow.commit()
        return StudentCredentials(
            student=_view(user, profile),
            sign_in_with=number,
            temporary_password=password,
        )

    async def reset_student_password(
        self, actor: Principal, student_id: UUID
    ) -> StudentCredentials:
        actor.require_realm(Realm.SCHOOL)
        now = self._clock.now()
        password = self._password()
        password_hash = await self._hasher.hash(password)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            user = await self._person(uow, student_id)
            if STUDENT not in user.roles or user.roles != frozenset({STUDENT}):
                raise ValidationFailed(
                    "Staff and parents reset their own password from the sign-in page.",
                    code="not_a_student",
                )
            await self._may_manage(uow, actor, user, write=True)
            if user.status is UserStatus.DISABLED:
                raise Conflict("This account is closed. Reopen it first.", code="account_closed")
            user.reset_password(password_hash)
            user.status = UserStatus.ACTIVE
            await uow.users.save(user)
            ended = await uow.sessions.revoke_all_for_user(user.id, now)
            profile = await uow.profiles.get(user.id)
            uow.audit(
                audit.by(
                    actor,
                    "people.student_password_reset",
                    target_type=_TARGET,
                    target_id=user.id,
                    sessions_ended=len(ended),
                )
            )
            await uow.commit()
        await self._revocations.revoke(ended)
        sign_in = (profile.admission_no if profile else None) or (
            user.email.value if user.email else ""
        )
        return StudentCredentials(
            student=_view(user, profile), sign_in_with=sign_in, temporary_password=password
        )
