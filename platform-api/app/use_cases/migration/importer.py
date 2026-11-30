"""Bring one school over from the old system.

The school must already exist here (created through the owner console, so it has a plan and an
owner). The import then runs in one transaction: either everything below comes over, or nothing
does. A dry run does all the work and rolls it back, so the report shows exactly what a real run
would do.

Order: people (with records and old passwords), sessions and terms, classes, subjects and who
teaches them, this session's class lists, parents, then attendance.

Every new record is remembered against its old id, so running the import again (after fixing
rejected records in the old system, say) only adds what is missing. People whose email already
exists here are matched, not duplicated or changed.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any
from uuid import UUID

from app.domain.academics.structure import (
    AcademicSession,
    Enrolment,
    SchoolClass,
    SchoolLevelCode,
    Subject,
    Term,
    normalise_code,
)
from app.domain.attendance.register import StudentMark
from app.domain.identity.guardians import GuardianLink, Relationship
from app.domain.identity.profile import (
    Gender,
    PersonProfile,
    clean_admission_no,
    normalise_phone,
)
from app.domain.identity.roles import Realm, SchoolRole
from app.domain.identity.user import UserAccount, UserStatus
from app.domain.migration import mapping
from app.domain.migration.mapping import Unmappable
from app.domain.shared.errors import DomainError, NotFound
from app.domain.shared.value_objects import EmailAddress, Slug
from app.use_cases.academics.sections import resolve_assignment, sectioned_roles
from app.use_cases.migration.source import LegacySource, OldUser
from app.use_cases.shared import audit
from app.use_cases.shared.ports import Clock, Scope, UnitOfWork, UnitOfWorkFactory

MAX_LISTED = 200
ATTENDANCE_BATCH = 5000
_UNUSABLE = "!invite-pending"  # not a hash any password can match
TEACHING = frozenset(
    {
        SchoolRole.CLASS_TEACHER.value,
        SchoolRole.SUBJECT_TEACHER.value,
        SchoolRole.HEAD_TEACHER.value,
        SchoolRole.PRINCIPAL.value,
        SchoolRole.VICE_PRINCIPAL.value,
        SchoolRole.ASSISTANT_HEAD_TEACHER.value,
    }
)
_GENDERS = {"male": Gender.MALE, "m": Gender.MALE, "female": Gender.FEMALE, "f": Gender.FEMALE}


@dataclass
class KindReport:
    read: int = 0
    imported: int = 0
    already: int = 0
    matched: int = 0
    rejected: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    rejected_count: int = 0
    notes_count: int = 0

    def reject(self, what: str, why: str) -> None:
        self.rejected_count += 1
        if len(self.rejected) < MAX_LISTED:
            self.rejected.append(f"{what}: {why}")

    def note(self, text: str) -> None:
        self.notes_count += 1
        if len(self.notes) < MAX_LISTED:
            self.notes.append(text)


@dataclass
class ImportReport:
    school: str
    committed: bool
    started_at: datetime
    finished_at: datetime | None = None
    source_counts: dict[str, int] = field(default_factory=dict)
    kinds: dict[str, KindReport] = field(default_factory=dict)

    def kind(self, name: str) -> KindReport:
        return self.kinds.setdefault(name, KindReport())

    def summary(self) -> dict[str, Any]:
        return {
            name: {
                "read": k.read,
                "imported": k.imported,
                "already": k.already,
                "matched": k.matched,
                "rejected": k.rejected_count,
            }
            for name, k in self.kinds.items()
        }


@dataclass
class _State:
    tenant_id: UUID
    owner_id: UUID
    now: datetime
    users: dict[str, UUID] = field(default_factory=dict)
    accounts: dict[UUID, UserAccount] = field(default_factory=dict)
    sessions: dict[str, AcademicSession] = field(default_factory=dict)
    terms: dict[str, UUID] = field(default_factory=dict)
    classes: dict[str, UUID] = field(default_factory=dict)
    subjects: dict[str, UUID] = field(default_factory=dict)
    current_session: AcademicSession | None = None
    student_class: dict[UUID, UUID] = field(default_factory=dict)


class LegacyImporter:
    def __init__(self, *, uow_factory: UnitOfWorkFactory, clock: Clock) -> None:
        self._uow_factory = uow_factory
        self._clock = clock

    async def run(self, *, school_slug: str, source: LegacySource, commit: bool) -> ImportReport:
        now = self._clock.now()
        report = ImportReport(school=school_slug, committed=False, started_at=now)
        report.source_counts = await source.counts()
        async with self._uow_factory(Scope.registry(), read_only=True) as uow:
            tenant = await uow.tenants.get_by_slug(Slug(school_slug))
        if tenant is None:
            raise NotFound(f"No school with the link name {school_slug!r}. Create it first.")
        async with self._uow_factory(Scope.tenant(tenant.id)) as uow:
            owners = await uow.users.school_users_with_roles(
                tenant.id, frozenset({SchoolRole.DIRECTOR.value})
            )
            owner = next((u for u in owners if u.primary_owner), owners[0] if owners else None)
            if owner is None:
                raise NotFound("The school has no director to record the import against.")
            state = _State(tenant_id=tenant.id, owner_id=owner.id, now=now)
            await self._users(uow, source, state, report.kind("users"))
            await self._sessions(uow, source, state, report)
            await self._classes(uow, source, state, report.kind("classes"))
            await self._subjects(uow, source, state, report.kind("subjects"))
            await self._enrolments(uow, source, state, report.kind("enrolments"))
            await self._guardians(uow, source, state, report.kind("guardians"))
            await self._attendance(uow, source, state, report.kind("attendance"))
            report.finished_at = self._clock.now()
            if commit:
                uow.audit(
                    audit.system(
                        "migration.school_imported",
                        target_type="tenant",
                        target_id=tenant.id,
                        tenant_id=tenant.id,
                        **report.summary(),
                    )
                )
                await uow.commit()
                report.committed = True
            else:
                await uow.rollback()  # audit: not needed. A dry run changes nothing.
        return report

    # ---- people --------------------------------------------------------------------------

    async def _users(
        self, uow: UnitOfWork, source: LegacySource, st: _State, rep: KindReport
    ) -> None:
        known = await uow.legacy_ids.known("user")
        sections = await uow.sections.list_sections()
        per_section = await sectioned_roles(uow)
        seen_emails: set[str] = set()
        added: dict[str, UUID] = {}
        for old in await source.users():
            rep.read += 1
            if old.id in known:
                st.users[old.id] = known[old.id]
                rep.already += 1
                continue
            try:
                email = EmailAddress(old.email)
            except DomainError:
                rep.reject(old.email or old.id, "email address is not valid")
                continue
            if email.value in seen_emails:
                rep.reject(email.value, "the same email appears twice in the old system")
                continue
            seen_emails.add(email.value)
            existing = await uow.users.get_school_user_by_email(st.tenant_id, email)
            if existing is not None:
                st.users[old.id] = existing.id
                st.accounts[existing.id] = existing
                added[old.id] = existing.id
                rep.matched += 1
                continue
            roles, dropped = mapping.roles(old.roles)
            if dropped:
                rep.note(f"{email.value}: old roles with no equivalent dropped: {dropped}")
            if not roles:
                rep.reject(email.value, "no role this system knows")
                continue
            usable = mapping.usable_password_hash(old.password_hash)
            status = UserStatus.ACTIVE if usable else UserStatus.PENDING
            if old.archived or not old.is_active:
                status = UserStatus.DISABLED
            elif not usable:
                rep.note(f"{email.value}: no usable password; send them an invitation")
            user = UserAccount.create(
                realm=Realm.SCHOOL,
                tenant_id=st.tenant_id,
                email=email,
                full_name=" ".join((old.name or email.value).split())[:160],
                password_hash=old.password_hash if usable and old.password_hash else _UNUSABLE,
                roles=roles,
                status=status,
                now=st.now,
            )
            await uow.users.add(user)
            st.users[old.id] = user.id
            st.accounts[user.id] = user
            added[old.id] = user.id
            rep.imported += 1
            await self._profile(uow, old, user, st, rep)
            if roles & per_section:
                await self._place(uow, old, user, sections, st, rep)
        await uow.legacy_ids.remember("user", added, st.now)

    async def _profile(
        self, uow: UnitOfWork, old: OldUser, user: UserAccount, st: _State, rep: KindReport
    ) -> None:
        email = user.email.value if user.email else str(user.id)
        admission = None
        if SchoolRole.STUDENT.value in user.roles and old.admission_no:
            try:
                admission = clean_admission_no(old.admission_no)
            except DomainError:
                rep.note(f"{email}: admission number {old.admission_no!r} not usable; left out")
            if admission and await uow.profiles.user_by_admission_no(admission):
                rep.note(f"{email}: admission number {admission} already used; left out")
                admission = None
        phone = None
        if old.phone:
            try:
                phone = normalise_phone(old.phone)
            except DomainError:
                rep.note(f"{email}: phone {old.phone!r} not usable; left out")
        gender = _GENDERS.get((old.gender or "").strip().lower())
        if not (admission or phone or gender):
            return
        profile = PersonProfile(tenant_id=st.tenant_id, user_id=user.id, updated_at=st.now)
        profile.update(
            admission_no=admission,
            gender=gender,
            date_of_birth=None,
            phone=phone,
            address=None,
            now=st.now,
        )
        await uow.profiles.save(profile)

    async def _place(
        self,
        uow: UnitOfWork,
        old: OldUser,
        user: UserAccount,
        sections: list[Any],
        st: _State,
        rep: KindReport,
    ) -> None:
        """Put section staff in the section that holds their old school level."""
        email = user.email.value if user.email else str(user.id)
        wanted: list[UUID] | None = None
        try:
            lvl = mapping.level(old.school_level) if old.school_level else None
        except Unmappable:
            lvl = None
        if lvl is not None:
            wanted = [s.id for s in sections if lvl.value in {x.value for x in s.levels}]
        try:
            chosen = await resolve_assignment(uow, user.roles, wanted or None)
        except DomainError:
            rep.note(f"{email}: choose the section they work in (not clear from the old data)")
            return
        if chosen:
            await uow.sections.assign(user.id, {s.id for s in chosen}, by=st.owner_id, now=st.now)

    # ---- sessions and terms --------------------------------------------------------------

    async def _sessions(
        self, uow: UnitOfWork, source: LegacySource, st: _State, report: ImportReport
    ) -> None:
        srep, trep = report.kind("sessions"), report.kind("terms")
        known_s = await uow.legacy_ids.known("session")
        known_t = await uow.legacy_ids.known("term")
        existing = {s.id: s for s in await uow.academics.list_sessions()}
        by_name = {s.name.casefold(): s for s in existing.values()}
        old_terms = await source.terms()
        terms_of: dict[str, list[Any]] = defaultdict(list)
        for t in old_terms:
            terms_of[t.session_id].append(t)
        added_s: dict[str, UUID] = {}
        current_old_session: str | None = None
        for old in await source.sessions():
            srep.read += 1
            if old.is_current:
                current_old_session = old.id
            if old.id in known_s and known_s[old.id] in existing:
                st.sessions[old.id] = existing[known_s[old.id]]
                srep.already += 1
                continue
            match = by_name.get(" ".join(old.name.split()).casefold())
            if match is not None:
                st.sessions[old.id] = match
                added_s[old.id] = match.id
                srep.matched += 1
                continue
            try:
                starts, ends = _span(old.start_date, old.end_date, terms_of.get(old.id, []))
                session = AcademicSession.create(
                    tenant_id=st.tenant_id,
                    name=old.name,
                    starts_on=starts,
                    ends_on=ends,
                    now=st.now,
                )
            except (Unmappable, DomainError) as exc:
                srep.reject(old.name, _why(exc))
                continue
            await uow.academics.add_session(session)
            st.sessions[old.id] = session
            added_s[old.id] = session.id
            srep.imported += 1
        await uow.legacy_ids.remember("session", added_s, st.now)

        added_t: dict[str, UUID] = {}
        current_term: Term | None = None
        target_terms: dict[UUID, list[Term]] = {}
        for old_t in old_terms:
            trep.read += 1
            parent = st.sessions.get(old_t.session_id)
            if parent is None:
                trep.reject(old_t.name, "its session wasn't brought over")
                continue
            if parent.id not in target_terms:
                target_terms[parent.id] = await uow.academics.list_terms(parent.id)
            if old_t.id in known_t:
                st.terms[old_t.id] = known_t[old_t.id]
                trep.already += 1
                continue
            try:
                code = mapping.term_code(old_t.code, old_t.name)
                same = next((t for t in target_terms[parent.id] if t.code is code), None)
                if same is not None:
                    st.terms[old_t.id] = same.id
                    added_t[old_t.id] = same.id
                    trep.matched += 1
                    if old_t.is_current:
                        current_term = same
                    continue
                t_start = mapping.day(old_t.start_date)
                t_end = mapping.day(old_t.end_date)
                if t_start is None or t_end is None:
                    raise Unmappable("the term has no start or end date")
                term = Term.create(
                    session=parent, code=code, name=old_t.name, starts_on=t_start, ends_on=t_end
                )
            except (Unmappable, DomainError) as exc:
                trep.reject(f"{parent.name} {old_t.name}", _why(exc))
                continue
            await uow.academics.add_term(term)
            target_terms[parent.id].append(term)
            st.terms[old_t.id] = term.id
            added_t[old_t.id] = term.id
            trep.imported += 1
            if old_t.is_current:
                current_term = term
        await uow.legacy_ids.remember("term", added_t, st.now)
        here_now = await uow.academics.current_term()
        if here_now is None and current_term is not None:
            await uow.academics.make_current(current_term)
            here_now = current_term
        if here_now is not None:
            st.current_session = await uow.academics.get_session(here_now.session_id)
        elif current_old_session and current_old_session in st.sessions:
            st.current_session = st.sessions[current_old_session]
            srep.note("No current term was marked; set the current term after the import.")

    # ---- classes and subjects ------------------------------------------------------------

    async def _classes(
        self, uow: UnitOfWork, source: LegacySource, st: _State, rep: KindReport
    ) -> None:
        known = await uow.legacy_ids.known("class")
        existing = {
            c.id: c for c in await uow.academics.list_classes(level=None, include_inactive=True)
        }
        by_code = {c.code: c for c in existing.values()}
        teachers: dict[str, str] = {}
        for link in await source.class_teachers():
            teachers.setdefault(link.left, link.right)
        added: dict[str, UUID] = {}
        for old in await source.classes():
            rep.read += 1
            if old.id in known and known[old.id] in existing:
                st.classes[old.id] = known[old.id]
                rep.already += 1
                continue
            try:
                level = mapping.level(old.school_level)
                try:
                    code = normalise_code(old.code or "")
                except DomainError:
                    code = normalise_code(mapping.code_from(old.name, old.id))
            except (Unmappable, DomainError) as exc:
                rep.reject(old.name, _why(exc))
                continue
            if code in by_code:
                st.classes[old.id] = by_code[code].id
                added[old.id] = by_code[code].id
                rep.matched += 1
                continue
            teacher = self._teacher(st, old.class_teacher_id or teachers.get(old.id), rep, old.name)
            try:
                cls = SchoolClass.create(
                    tenant_id=st.tenant_id,
                    name=old.name,
                    code=code,
                    school_level=level,
                    capacity=old.capacity if old.capacity and old.capacity > 0 else None,
                    class_teacher_id=teacher,
                )
            except DomainError as exc:
                rep.reject(old.name, _why(exc))
                continue
            cls.active = old.active
            await uow.academics.add_class(cls)
            if not old.active:
                await uow.academics.save_class(cls)
            by_code[code] = cls
            st.classes[old.id] = cls.id
            added[old.id] = cls.id
            rep.imported += 1
        await uow.legacy_ids.remember("class", added, st.now)

    def _teacher(self, st: _State, old_id: str | None, rep: KindReport, what: str) -> UUID | None:
        if not old_id:
            return None
        new = st.users.get(old_id)
        account = st.accounts.get(new) if new else None
        if new is None or (account is not None and not account.roles & TEACHING):
            rep.note(f"{what}: its teacher wasn't brought over as a teacher; assign one")
            return None
        return new

    async def _subjects(
        self, uow: UnitOfWork, source: LegacySource, st: _State, rep: KindReport
    ) -> None:
        known = await uow.legacy_ids.known("subject")
        existing: dict[tuple[str, str], Subject] = {}
        for lvl in SchoolLevelCode:
            for s in await uow.academics.list_subjects(level=lvl.value):
                existing[(s.code, lvl.value)] = s
        ids = {s.id for s in existing.values()}
        teachers: dict[str, list[str]] = defaultdict(list)
        for link in await source.subject_teachers():
            teachers[link.left].append(link.right)
        added: dict[str, UUID] = {}
        for old in await source.subjects():
            rep.read += 1
            subject_id: UUID | None = None
            if old.id in known and known[old.id] in ids:
                subject_id = known[old.id]
                rep.already += 1
            else:
                try:
                    level = mapping.level(old.school_level)
                    try:
                        code = normalise_code(old.code or "")
                    except DomainError:
                        code = normalise_code(mapping.code_from(old.name, old.id))
                except (Unmappable, DomainError) as exc:
                    rep.reject(old.name, _why(exc))
                    continue
                same = existing.get((code, level.value))
                if same is not None:
                    subject_id = same.id
                    rep.matched += 1
                else:
                    subject = Subject.create(
                        tenant_id=st.tenant_id, name=old.name, code=code, school_level=level
                    )
                    subject.active = old.active
                    await uow.academics.add_subject(subject)
                    existing[(code, level.value)] = subject
                    ids.add(subject.id)
                    subject_id = subject.id
                    rep.imported += 1
                added[old.id] = subject_id
            st.subjects[old.id] = subject_id
            candidates = [t for t in teachers.get(old.id, []) if st.users.get(t)]
            if len(candidates) > 1:
                rep.note(f"{old.name}: several teachers in the old system; check each class")
            teacher = self._teacher(st, candidates[0] if candidates else None, rep, old.name)
            for class_old in mapping.json_list(old.class_ids):
                class_id = st.classes.get(class_old)
                if class_id is None:
                    continue
                cls = await uow.academics.get_class(class_id)
                if cls is None or subject_id in cls.subject_ids:
                    continue
                await uow.academics.link_subject(class_id, subject_id, teacher)
        await uow.legacy_ids.remember("subject", added, st.now)

    # ---- class lists and parents ---------------------------------------------------------

    async def _enrolments(
        self, uow: UnitOfWork, source: LegacySource, st: _State, rep: KindReport
    ) -> None:
        session = st.current_session
        links = await source.enrolments()
        rep.read = len(links)
        if session is None:
            if links:
                rep.reject("class lists", "no current session to put students in")
            return
        latest: dict[str, Any] = {}
        for link in links:
            prior = latest.get(link.left)
            if prior is not None:
                rep.note(f"student {link.left}: in more than one class; kept the most recent")
            if prior is None or (link.created_at or st.now) >= (prior.created_at or st.now):
                latest[link.left] = link
        for old_student, link in latest.items():
            student = st.users.get(old_student)
            class_id = st.classes.get(link.right)
            if student is None or class_id is None:
                rep.reject(f"student {old_student}", "the student or class wasn't brought over")
                continue
            account = st.accounts.get(student)
            if account is not None and SchoolRole.STUDENT.value not in account.roles:
                rep.reject(f"student {old_student}", "the account isn't a student")
                continue
            current = await uow.academics.active_enrolment(student, session.id)
            if current is not None:
                st.student_class[student] = current.class_id
                rep.already += 1
                continue
            await uow.academics.add_enrolment(
                Enrolment.create(
                    tenant_id=st.tenant_id,
                    student_id=student,
                    class_id=class_id,
                    session_id=session.id,
                    now=st.now,
                )
            )
            st.student_class[student] = class_id
            rep.imported += 1

    async def _guardians(
        self, uow: UnitOfWork, source: LegacySource, st: _State, rep: KindReport
    ) -> None:
        for link in await source.guardians():
            rep.read += 1
            parent_id, student_id = st.users.get(link.left), st.users.get(link.right)
            parent = await uow.users.get(parent_id) if parent_id else None
            student = await uow.users.get(student_id) if student_id else None
            if parent is None or student is None:
                rep.reject(
                    f"{link.left} -> {link.right}", "the parent or student wasn't brought over"
                )
                continue
            existing = await uow.guardians.guardians_of(student.id)
            if any(g.parent_id == parent.id for g in existing):
                rep.already += 1
                continue
            try:
                new = GuardianLink.create(
                    parent=parent,
                    student=student,
                    relationship=Relationship.GUARDIAN,
                    existing_count=len(existing),
                    by=st.owner_id,
                    now=st.now,
                )
            except DomainError as exc:
                rep.reject(_label(parent, student), _why(exc))
                continue
            await uow.guardians.add(new)
            rep.imported += 1

    # ---- attendance ----------------------------------------------------------------------

    async def _attendance(
        self, uow: UnitOfWork, source: LegacySource, st: _State, rep: KindReport
    ) -> None:
        spans = [(s.starts_on, s.ends_on, s.id) for s in await uow.academics.list_sessions()]
        async for batch in source.attendance(ATTENDANCE_BATCH):
            marks: dict[tuple[UUID, date], StudentMark] = {}
            for old in batch:
                rep.read += 1
                student = st.users.get(old.student_id)
                if student is None:
                    rep.reject(f"attendance {old.date}", "the student wasn't brought over")
                    continue
                try:
                    day = mapping.day(old.date)
                    status = mapping.attendance(old.status)
                except Unmappable as exc:
                    rep.reject(f"attendance {old.date}", str(exc))
                    continue
                if day is None:
                    rep.reject("attendance", "no date")
                    continue
                session_id = next((sid for a, b, sid in spans if a <= day <= b), None)
                if session_id is None:
                    rep.reject(f"attendance {day}", "falls outside every session")
                    continue
                class_id = st.classes.get(old.class_id or "") or st.student_class.get(student)
                if class_id is None:
                    rep.reject(f"attendance {day}", "no class to record it against")
                    continue
                marks[(student, day)] = StudentMark.record(
                    tenant_id=st.tenant_id,
                    class_id=class_id,
                    session_id=session_id,
                    student_id=student,
                    day=day,
                    status=status,
                    marked_by=st.users.get(old.marked_by or "") or st.owner_id,
                    now=st.now,
                    note=(old.notes or "").strip()[:300] or None,
                )
            if marks:
                added = await uow.attendance.import_marks(list(marks.values()))
                rep.imported += added
                rep.already += len(marks) - added


def _span(start: str | None, end: str | None, terms: list[Any]) -> tuple[date, date]:
    starts, ends = mapping.day(start), mapping.day(end)
    term_days = [
        d for t in terms for d in (mapping.day(t.start_date), mapping.day(t.end_date)) if d
    ]
    starts = starts or (min(term_days) if term_days else None)
    ends = ends or (max(term_days) if term_days else None)
    if starts is None or ends is None:
        raise Unmappable("the session has no dates and its terms have none either")
    return starts, ends


def _why(exc: Exception) -> str:
    return exc.message if isinstance(exc, DomainError) else str(exc)


def _label(parent: UserAccount, student: UserAccount) -> str:
    return f"{parent.full_name} -> {student.full_name}"
