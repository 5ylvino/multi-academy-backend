"""The school's admission-number pattern, and issuing the next number from it."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from app.domain.identity.admission import AdmissionPattern, YearStyle
from app.domain.identity.roles import Realm
from app.domain.shared.errors import ValidationFailed
from app.use_cases.shared import audit
from app.use_cases.shared.ports import Clock, Scope, UnitOfWork, UnitOfWorkFactory
from app.use_cases.shared.principal import Principal

CONFIGURE = "organization_settings:configure"
MAX_START = 999_999


async def admission_year(uow: UnitOfWork, today: date) -> int:
    """The start year of the current session, or the calendar year without one."""
    term = await uow.academics.current_term()
    if term is not None:
        session = await uow.academics.get_session(term.session_id)
        if session is not None:
            return session.starts_on.year
    return today.year


async def issue_admission_no(uow: UnitOfWork, today: date) -> str:
    """The next unused number in the school's pattern. Numbers typed by hand that happen to
    match are skipped, never reissued."""
    pattern = await uow.profiles.admission_pattern()
    year = await admission_year(uow, today)
    key = pattern.counter_key(year)
    while True:
        number = pattern.format(year, await uow.profiles.next_admission_number(key))
        if await uow.profiles.user_by_admission_no(number) is None:
            return number


@dataclass(frozen=True, slots=True)
class AdmissionSettingsView:
    prefix: str
    year: str
    separator: str
    digits: int
    restart_yearly: bool
    #: The number the next student added without one would get.
    next_number: str


def _fields(p: AdmissionPattern) -> dict[str, object]:
    return {
        "prefix": p.prefix,
        "year": p.year.value,
        "separator": p.separator,
        "digits": p.digits,
        "restart_yearly": p.restart_yearly,
    }


class AdmissionNumbers:
    def __init__(self, *, uow_factory: UnitOfWorkFactory, clock: Clock) -> None:
        self._uow_factory = uow_factory
        self._clock = clock

    async def _view(self, uow: UnitOfWork, pattern: AdmissionPattern) -> AdmissionSettingsView:
        year = await admission_year(uow, self._clock.now().date())
        last = await uow.profiles.last_admission_number(pattern.counter_key(year))
        return AdmissionSettingsView(
            prefix=pattern.prefix,
            year=pattern.year.value,
            separator=pattern.separator,
            digits=pattern.digits,
            restart_yearly=pattern.restart_yearly,
            next_number=pattern.format(year, last + 1),
        )

    async def settings(self, actor: Principal) -> AdmissionSettingsView:
        actor.require_realm(Realm.SCHOOL)
        actor.require(CONFIGURE)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            return await self._view(uow, await uow.profiles.admission_pattern())

    async def update(
        self,
        actor: Principal,
        *,
        prefix: str | None,
        year: YearStyle | None,
        separator: str | None,
        digits: int | None,
        restart_yearly: bool | None,
        next_sequence: int | None,
    ) -> AdmissionSettingsView:
        """Shapes numbers issued from now on; numbers already given never change.
        ``next_sequence`` sets where the current sequence continues (for a school moving
        over with numbers already in use)."""
        actor.require_realm(Realm.SCHOOL)
        actor.require(CONFIGURE)
        if next_sequence is not None and not 1 <= next_sequence <= MAX_START:
            raise ValidationFailed(
                f"Start from 1 to {MAX_START}.", details={"field": "next_sequence"}
            )
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            before = await uow.profiles.admission_pattern()
            after = before.changed(
                prefix=prefix,
                year=year,
                separator=separator,
                digits=digits,
                restart_yearly=restart_yearly,
            )
            await uow.profiles.save_admission_pattern(after)
            if next_sequence is not None:
                key = after.counter_key(await admission_year(uow, self._clock.now().date()))
                await uow.profiles.set_admission_counter(key, next_sequence - 1)
            uow.audit(
                audit.by(
                    actor,
                    "people.admission_pattern_changed",
                    target_type="school",
                    target_id=actor.school_tenant_id,
                    before=_fields(before),
                    after=_fields(after),
                    next_sequence=next_sequence,
                )
            )
            view = await self._view(uow, after)
            await uow.commit()
        return view


__all__ = ["AdmissionNumbers", "AdmissionSettingsView", "issue_admission_no"]
