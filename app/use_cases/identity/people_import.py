"""Bringing many students, staff or parents in at once from the school's own spreadsheet.

The flow has four steps, and nothing is saved until the last:

1. ``template``: an empty sheet with every column we can take, for schools starting fresh.
2. ``read``: the school uploads its own file (any columns, any order). We send back the rows as
   text and a suggested field for each column (``suggest_mapping``); the school corrects it.
3. ``preview``: the browser sends the rows with the school's mapping applied (field to value).
   Each row comes back ready, with warnings, or with errors, and what will happen to it. The
   school fixes rows (one at a time or many at once) and previews again as often as it likes.
4. ``commit``: the rows the school chose are checked again the same way. If any has an error
   now, nothing is saved. Otherwise everything is saved in one transaction: students with a
   one-time password each (shown once, for the school to print), staff and parents invited by
   email, parents linked to their children, students placed in their class.

Who may: ``users:create`` for any import; ``students:update`` too to link parents or place
students in classes (the same rights as doing it one person at a time); ``roles:assign`` to give
leadership roles. Section heads place students only in classes of their own sections.

Duplicates: an email or admission number already at the school, or twice in the file, is an
error. A student whose name (and birthday, when both have one) matches a student already here,
or another row, is a warning: often a re-upload, sometimes two children with the same name.
A parent whose email is already a parent here is linked, not invited again; siblings in one
file share one parent account.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Literal
from uuid import UUID

from app.domain.academics.sections import Section
from app.domain.academics.structure import Enrolment, SchoolClass
from app.domain.identity.events import UserInvited
from app.domain.identity.guardians import MAX_GUARDIANS_PER_STUDENT, GuardianLink, Relationship
from app.domain.identity.invite import UserInvite
from app.domain.identity.people_import import (
    FIELDS,
    MAX_ROWS,
    PARENT_GROUPS,
    STAFF_DEFAULT_ROLE,
    ImportField,
    ImportKind,
    Need,
    PeopleImportRecord,
    clean,
    compose_name,
    field_keys,
    match_key,
    name_key,
    read_admission_no,
    read_date,
    read_email,
    read_gender,
    read_phone,
    read_relationship,
    read_roles,
    split_list,
    suggest_mapping,
    unique_headers,
)
from app.domain.identity.people_import import MAX_COLUMNS as _MAX_COLUMNS
from app.domain.identity.profile import Gender, PersonProfile, check_birthday
from app.domain.identity.roles import Realm, SchoolRole
from app.domain.identity.user import UserAccount, UserStatus
from app.domain.shared.errors import Conflict, NotFound, PermissionDenied, ValidationFailed
from app.domain.shared.value_objects import EmailAddress
from app.use_cases.academics.sections import check_fit, scope_of, sectioned_roles
from app.use_cases.identity.admission import issue_admission_no
from app.use_cases.identity.manage_school_users import PRIVILEGED_ROLES
from app.use_cases.shared import audit
from app.use_cases.shared.ports import (
    Clock,
    PasswordHasher,
    Scope,
    SecretGenerator,
    SecretHasher,
    SheetRow,
    SpreadsheetReader,
    UnitOfWork,
    UnitOfWorkFactory,
)
from app.use_cases.shared.principal import Principal

STUDENT = SchoolRole.STUDENT.value
PARENT = SchoolRole.PARENT.value
CREATE = "users:create"
LINK = "students:update"
MAX_NAME = 160
#: Passwords hashed at once while saving students (Argon2 uses ~19 MiB each).
_HASHING = 4
#: No 0/O or 1/I/l, so a password read off a printed slip can't be mistyped.
_ALPHABET = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_UNUSABLE_PASSWORD = "!invite-pending"  # noqa: S105 - not a hash any password can match
_TARGET = "school_user"

Level = Literal["error", "warning", "info"]


# ---- what the screens get ------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FieldView:
    key: str
    label: str
    need: str
    example: str
    hint: str
    group: str

    @classmethod
    def of(cls, f: ImportField) -> FieldView:
        return cls(f.key, f.label, f.need.value, f.example, f.hint, f.group)


@dataclass(frozen=True, slots=True)
class SheetView:
    kind: str
    file_name: str
    sheet: str
    sheets: list[str]
    header_row: int
    headers: list[str]
    #: A suggested field for each column, or ``None`` to leave it out.
    suggested: list[str | None]
    rows: list[SheetRow]
    truncated: bool
    fields: list[FieldView]


@dataclass(frozen=True, slots=True)
class Issue:
    field: str | None
    level: Level
    code: str
    message: str


@dataclass(frozen=True, slots=True)
class ParentView:
    relationship: str
    name: str
    email: str
    #: ``invite`` (new account), ``link`` (a parent already here) or ``same`` (invited by an
    #: earlier row of this file).
    action: str


@dataclass(frozen=True, slots=True)
class RowCheck:
    number: int
    status: Literal["ready", "warning", "error"]
    #: ``create`` (student), ``invite`` (staff or new parent), ``link`` (parent already here).
    action: str
    full_name: str
    email: str | None
    issues: list[Issue]
    admission_no: str | None = None
    class_name: str | None = None
    roles: list[str] = field(default_factory=list)
    sections: list[str] = field(default_factory=list)
    parents: list[ParentView] = field(default_factory=list)
    children: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class PreviewView:
    kind: str
    rows: list[RowCheck]
    ready: int
    warnings: int
    errors: int
    #: Things about the whole import, such as "no current term", shown above the rows.
    notices: list[Issue]


@dataclass(frozen=True, slots=True)
class CredentialView:
    number: int
    full_name: str
    admission_no: str
    sign_in_with: str
    temporary_password: str
    class_name: str | None


@dataclass(frozen=True, slots=True)
class CommitView:
    import_id: UUID
    kind: str
    students_created: int
    staff_invited: int
    parents_invited: int
    links_added: int
    enrolled: int
    #: Students' one-time passwords. Shown once; never stored or shown again.
    credentials: list[CredentialView]


@dataclass(frozen=True, slots=True)
class ImportHistoryView:
    id: UUID
    kind: str
    file_name: str
    created_by: str
    created_at: datetime
    rows: int
    people_created: int
    links_added: int
    enrolled: int


@dataclass(frozen=True, slots=True)
class ImportRow:
    """One row as the browser sends it: the sheet's row number and field values."""

    number: int
    values: Mapping[str, str]


# ---- plans: what a valid row will do ----------------------------------------------------


@dataclass(slots=True)
class _ParentPlan:
    relationship: Relationship
    email: EmailAddress
    name: str
    phone: str | None
    existing: UserAccount | None
    #: Row number that first invites this new parent in this file, when not this one.
    first_row: int | None = None


@dataclass(slots=True)
class _RowPlan:
    number: int
    full_name: str = ""
    email: EmailAddress | None = None
    admission_no: str | None = None
    gender: Gender | None = None
    date_of_birth: date | None = None
    phone: str | None = None
    address: str | None = None
    school_class: SchoolClass | None = None
    roles: frozenset[str] = frozenset()
    sections: list[Section] = field(default_factory=list)
    parents: list[_ParentPlan] = field(default_factory=list)
    #: Parents import: the parent already here, and the children to link with names.
    existing: UserAccount | None = None
    relationship: Relationship = Relationship.GUARDIAN
    children: list[tuple[UUID, str]] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)

    def add(self, level: Level, field_key: str | None, code: str, message: str) -> None:
        self.issues.append(Issue(field_key, level, code, message))

    @property
    def has_errors(self) -> bool:
        return any(i.level == "error" for i in self.issues)


@dataclass(slots=True)
class _Context:
    """What the checks need from the database, read once for all rows."""

    today: date
    users_by_email: dict[str, UserAccount]
    by_admission: dict[str, UUID]
    names: dict[UUID, str]
    #: Every student here: ``name_key`` to ids.
    students_by_name: dict[str, list[UUID]]
    birthdays: dict[UUID, date | None]
    admission_of: dict[UUID, str | None]
    classes: dict[str, list[SchoolClass]]
    class_counts: dict[UUID, int]
    has_term: bool
    session_id: UUID | None
    covers: set[str] | None  # None: every level
    sections: list[Section]
    sections_by_key: dict[str, list[Section]]
    sectioned: frozenset[str]
    guardians: dict[UUID, set[UUID]]
    can_assign: bool
    can_link: bool


def _view_issue(level: Level, code: str, message: str) -> Issue:
    return Issue(None, level, code, message)


def _status(issues: Iterable[Issue]) -> Literal["ready", "warning", "error"]:
    levels = {i.level for i in issues}
    return "error" if "error" in levels else "warning" if "warning" in levels else "ready"


def _role_names(roles: Iterable[str]) -> str:
    return ", ".join(sorted(r.replace("_", " ") for r in roles))


def _who(user: UserAccount) -> str:
    if STUDENT in user.roles:
        return "a student"
    if PARENT in user.roles and len(user.roles) == 1:
        return "a parent"
    return f"a staff member ({_role_names(r for r in user.roles if r != PARENT)})"


class PeopleImport:
    def __init__(
        self,
        *,
        uow_factory: UnitOfWorkFactory,
        clock: Clock,
        hasher: PasswordHasher,
        secrets: SecretGenerator,
        secret_hasher: SecretHasher,
        spreadsheets: SpreadsheetReader,
    ) -> None:
        self._uow_factory = uow_factory
        self._clock = clock
        self._hasher = hasher
        self._secrets = secrets
        self._secret_hasher = secret_hasher
        self._sheets = spreadsheets

    # ---- steps 1 and 2: template and reading a file ---------------------------------------------

    @staticmethod
    def _allowed(actor: Principal) -> None:
        actor.require_realm(Realm.SCHOOL)
        actor.require(CREATE)

    def fields(self, actor: Principal, kind: ImportKind) -> list[FieldView]:
        self._allowed(actor)
        return [FieldView.of(f) for f in FIELDS[kind]]

    async def template(self, actor: Principal, kind: ImportKind, fmt: str) -> bytes:
        self._allowed(actor)
        fields = FIELDS[kind]
        # The template uses one full-name column; first and last names are for schools' own
        # sheets that have them.
        shown = [f for f in fields if f.key not in {"first_name", "middle_name", "last_name"}]
        header = [f.label for f in shown]
        example = [f.example for f in shown]
        notes = [
            f"How to fill in the {kind.value} sheet",
            "Keep the header row. One person per row. Columns may be in any order, and you "
            "may delete the columns you don't need, or use your own sheet instead: you match "
            "its columns to ours when you upload it.",
            "Delete the example row before uploading.",
            "",
            *[
                f"{f.label}{' (needed)' if f.need is Need.REQUIRED else ''}: "
                f"{f.hint or 'optional.'} Example: {f.example}"
                for f in shown
            ],
        ]
        if kind is ImportKind.STUDENTS:
            notes += [
                "",
                "Parents: fill in a father, mother or guardian with at least an email to invite "
                "them and link them to the student. A parent already at the school is linked, "
                "not invited again. Siblings may share a parent's email.",
            ]
        if kind is ImportKind.PARENTS:
            notes += [
                "",
                "Import students first, so their admission numbers exist. A parent already at "
                "the school (same email) gets the new children linked.",
            ]
        return await asyncio.to_thread(
            self._sheets.write,
            [(kind.value.capitalize(), [header, example])],
            fmt=fmt,
            notes=notes,
        )

    async def read(
        self,
        actor: Principal,
        kind: ImportKind,
        *,
        data: bytes,
        file_name: str,
        sheet: str | None,
    ) -> SheetView:
        self._allowed(actor)
        # Parsing a workbook is CPU work: keep it off the event loop.
        table = await asyncio.to_thread(
            self._sheets.read,
            data,
            filename=file_name,
            sheet=sheet,
            max_rows=MAX_ROWS,
            max_columns=_MAX_COLUMNS,
        )
        headers = unique_headers(table.headers)
        samples = [[r.cells[i] for r in table.rows[:25]] for i in range(len(headers))]
        return SheetView(
            kind=kind.value,
            file_name=file_name,
            sheet=table.sheet,
            sheets=table.sheets,
            header_row=table.header_row,
            headers=headers,
            suggested=suggest_mapping(kind, headers, samples),
            rows=table.rows,
            truncated=table.truncated,
            fields=[FieldView.of(f) for f in FIELDS[kind]],
        )

    # ---- step 3: preview ----------------------------------------------------------------------

    async def preview(
        self,
        actor: Principal,
        kind: ImportKind,
        rows: Sequence[ImportRow],
        *,
        default_section_ids: Sequence[UUID] = (),
    ) -> PreviewView:
        self._allowed(actor)
        self._check_size(rows)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            plans, notices = await self._plan(uow, actor, kind, rows, default_section_ids)
        return self._preview_view(kind, plans, notices)

    @staticmethod
    def _check_size(rows: Sequence[ImportRow]) -> None:
        if not rows:
            raise ValidationFailed("There are no rows to import.", code="no_rows")
        if len(rows) > MAX_ROWS:
            raise ValidationFailed(
                f"Import up to {MAX_ROWS} rows at a time. Split the list into several files.",
                code="too_many_rows",
            )

    def _preview_view(
        self, kind: ImportKind, plans: list[_RowPlan], notices: list[Issue]
    ) -> PreviewView:
        checks = [self._row_view(kind, p) for p in plans]
        return PreviewView(
            kind=kind.value,
            rows=checks,
            ready=sum(1 for c in checks if c.status == "ready"),
            warnings=sum(1 for c in checks if c.status == "warning"),
            errors=sum(1 for c in checks if c.status == "error"),
            notices=notices,
        )

    @staticmethod
    def _row_view(kind: ImportKind, p: _RowPlan) -> RowCheck:
        if kind is ImportKind.STUDENTS:
            action = "create"
        elif kind is ImportKind.STAFF:
            action = "invite"
        else:
            action = "link" if p.existing is not None else "invite"
        parents = [
            ParentView(
                relationship=pp.relationship.value,
                name=pp.existing.full_name if pp.existing else pp.name,
                email=pp.email.value,
                action="link" if pp.existing else "same" if pp.first_row else "invite",
            )
            for pp in p.parents
        ]
        return RowCheck(
            number=p.number,
            status=_status(p.issues),
            action=action,
            full_name=p.existing.full_name if p.existing else p.full_name,
            email=p.email.value if p.email else None,
            issues=p.issues,
            admission_no=p.admission_no,
            class_name=p.school_class.name if p.school_class else None,
            roles=sorted(p.roles),
            sections=sorted(s.name for s in p.sections),
            parents=parents,
            children=[name for _, name in p.children],
        )

    # ---- the checks ----------------------------------------------------------------------------

    async def _context(
        self, uow: UnitOfWork, actor: Principal, kind: ImportKind, rows: Sequence[ImportRow]
    ) -> _Context:
        emails: set[str] = set()
        numbers: set[str] = set()
        email_keys = {"email"} | {f"{g}_email" for g, _ in PARENT_GROUPS}
        for row in rows:
            for key in email_keys:
                try:
                    if (address := read_email(row.values.get(key, ""))) is not None:
                        emails.add(address.value)
                except ValidationFailed:
                    pass
            raw = [row.values.get("admission_no", "")]
            if kind is ImportKind.PARENTS:
                raw = split_list(row.values.get("children", ""))
            for item in raw:
                try:
                    if (number := read_admission_no(item)) is not None:
                        numbers.add(number)
                except ValidationFailed:
                    pass
        users_by_email = await uow.users.school_users_by_emails(emails)
        by_admission = await uow.profiles.users_by_admission_nos(numbers)
        students: list[tuple[UUID, str]] = []
        if kind is not ImportKind.STAFF:
            students = await uow.users.student_names()
        names = dict(students)
        names |= await uow.users.school_names(set(by_admission.values()) - names.keys())
        students_by_name: dict[str, list[UUID]] = defaultdict(list)
        for user_id, full_name in students:
            students_by_name[name_key(full_name)].append(user_id)
        birthdays: dict[UUID, date | None] = {}
        admission_of: dict[UUID, str | None] = {}
        guardians: dict[UUID, set[UUID]] = {}
        if kind is ImportKind.STUDENTS:
            # Profiles only for students whose name matches a row, for the duplicate check.
            row_keys = {
                name_key(self._name(r.values)) for r in rows if self._name(r.values).strip()
            }
            wanted = {i for k in row_keys for i in students_by_name.get(k, [])}
            profiles = await uow.profiles.many(wanted)
            birthdays = {i: p.date_of_birth for i, p in profiles.items()}
            admission_of = {i: p.admission_no for i, p in profiles.items()}
        if kind is ImportKind.PARENTS:
            guardians = await uow.guardians.guardians_of_many(set(names))
            profiles = await uow.profiles.many(set(names))
            admission_of = {i: p.admission_no for i, p in profiles.items()}

        classes: dict[str, list[SchoolClass]] = defaultdict(list)
        class_counts: dict[UUID, int] = {}
        term = await uow.academics.current_term()
        covers: set[str] | None = None
        if kind is ImportKind.STUDENTS and any(clean(r.values.get("class", "")) for r in rows):
            for school_class in await uow.academics.list_classes(
                level=None, include_inactive=False
            ):
                keys = {match_key(school_class.name), match_key(school_class.code)}
                for k in keys:
                    classes[k].append(school_class)
            scope = await scope_of(uow, actor)
            covers = None if scope.whole_school else set(scope.levels)
            if term is not None:
                wanted_keys = {match_key(r.values.get("class", "")) for r in rows}
                for k in wanted_keys:
                    for school_class in classes.get(k, []):
                        if school_class.id not in class_counts:
                            class_counts[
                                school_class.id
                            ] = await uow.academics.count_active_in_class(
                                school_class.id, term.session_id
                            )
        sections: list[Section] = []
        sections_by_key: dict[str, list[Section]] = defaultdict(list)
        sectioned: frozenset[str] = frozenset()
        if kind is ImportKind.STAFF:
            sections = await uow.sections.list_sections()
            for section in sections:
                for k in {match_key(section.name), match_key(section.code)}:
                    sections_by_key[k].append(section)
            sectioned = await sectioned_roles(uow)
        return _Context(
            today=self._clock.now().date(),
            users_by_email=users_by_email,
            by_admission=by_admission,
            names=names,
            students_by_name=students_by_name,
            birthdays=birthdays,
            admission_of=admission_of,
            classes=classes,
            class_counts=class_counts,
            has_term=term is not None,
            session_id=term.session_id if term else None,
            covers=covers,
            sections=sections,
            sections_by_key=sections_by_key,
            sectioned=sectioned,
            guardians=guardians,
            can_assign=actor.permissions.allows("roles:assign"),
            can_link=actor.permissions.allows(LINK),
        )

    @staticmethod
    def _name(values: Mapping[str, str]) -> str:
        return compose_name(
            values.get("full_name", ""),
            values.get("first_name", ""),
            values.get("middle_name", ""),
            values.get("last_name", ""),
        )

    async def _plan(
        self,
        uow: UnitOfWork,
        actor: Principal,
        kind: ImportKind,
        rows: Sequence[ImportRow],
        default_section_ids: Sequence[UUID],
    ) -> tuple[list[_RowPlan], list[Issue]]:
        known = field_keys(kind)
        unknown = sorted({k for r in rows for k in r.values} - known)
        if unknown:
            raise ValidationFailed(
                f"These columns aren't for a {kind.value} import: {', '.join(unknown)}.",
                code="unknown_fields",
                details={"fields": unknown},
            )
        ctx = await self._context(uow, actor, kind, rows)
        notices: list[Issue] = []
        if kind is ImportKind.STUDENTS:
            plans = self._check_students(ctx, rows, notices)
        elif kind is ImportKind.STAFF:
            plans = self._check_staff(ctx, rows, default_section_ids, notices)
        else:
            plans = self._check_parents(ctx, rows, notices)
        return plans, notices

    def _common(self, ctx: _Context, plan: _RowPlan, values: Mapping[str, str]) -> None:
        """Name, gender, birthday, phone and address: the same for every kind."""
        plan.full_name = self._name(values)
        if not plan.full_name:
            plan.add("error", "full_name", "name_missing", "Add the person's name.")
        elif len(plan.full_name) < 2:
            plan.add("error", "full_name", "name_too_short", "The name is too short.")
        elif len(plan.full_name) > MAX_NAME:
            plan.add(
                "error", "full_name", "name_too_long", f"Keep the name to {MAX_NAME} characters."
            )
        if "gender" in values:
            try:
                plan.gender = read_gender(values["gender"])
            except ValidationFailed as exc:
                plan.add("warning", "gender", exc.code, f"{exc.message} It will be left blank.")
        if "date_of_birth" in values:
            try:
                born = read_date(values["date_of_birth"], today=ctx.today)
                plan.date_of_birth = check_birthday(born, today=ctx.today)
            except ValidationFailed as exc:
                message = (
                    exc.message
                    if exc.code == "date_unreadable"
                    else f"“{clean(values['date_of_birth'])}” isn't a real date of birth."
                )
                plan.add("warning", "date_of_birth", "date_unreadable", f"{message} Left blank.")
        if "phone" in values:
            try:
                plan.phone = read_phone(values["phone"])
            except ValidationFailed as exc:
                plan.add("warning", "phone", exc.code, f"{exc.message} It will be left blank.")
        if "address" in values:
            plan.address = clean(values["address"]) or None

    def _email(
        self,
        ctx: _Context,
        plan: _RowPlan,
        values: Mapping[str, str],
        seen: dict[str, int],
        *,
        required: bool,
    ) -> None:
        raw = values.get("email", "")
        try:
            plan.email = read_email(raw)
        except ValidationFailed as exc:
            if required:
                plan.add("error", "email", exc.code, exc.message)
            else:
                plan.add("warning", "email", exc.code, f"{exc.message} It will be left blank.")
            return
        if plan.email is None:
            if required:
                plan.add(
                    "error",
                    "email",
                    "email_missing",
                    "Add an email address: the invitation to sign in goes there.",
                )
            return
        if (first := seen.get(plan.email.value)) is not None:
            plan.add(
                "error",
                "email",
                "duplicate_in_file",
                f"Row {first} has the same email. Each person needs their own.",
            )
        else:
            seen[plan.email.value] = plan.number

    # students

    def _check_students(
        self, ctx: _Context, rows: Sequence[ImportRow], notices: list[Issue]
    ) -> list[_RowPlan]:
        plans: list[_RowPlan] = []
        emails: dict[str, int] = {}
        numbers: dict[str, int] = {}
        people: dict[str, list[tuple[date | None, int]]] = defaultdict(list)
        planned_in_class: dict[UUID, int] = defaultdict(int)
        new_parent_rows: dict[str, int] = {}
        wants_class = any(clean(r.values.get("class", "")) for r in rows)
        wants_parents = any(
            clean(r.values.get(f"{g}_{part}", ""))
            for r in rows
            for g, _ in PARENT_GROUPS
            for part in ("name", "email", "phone")
        )
        if wants_class and not ctx.has_term:
            notices.append(
                _view_issue(
                    "error",
                    "no_current_term",
                    "Set the current term (Academics > Sessions) before placing students in "
                    "classes, or leave the Class column out.",
                )
            )
        if (wants_class or wants_parents) and not ctx.can_link:
            raise PermissionDenied(
                "You can add students, but placing them in classes and linking parents needs a "
                "leader's rights. Leave out the Class and parent columns.",
                details={"missing": [LINK]},
            )
        for row in rows:
            plan = _RowPlan(number=row.number)
            values = row.values
            self._common(ctx, plan, values)
            self._email(ctx, plan, values, emails, required=False)
            if plan.email is not None and (user := ctx.users_by_email.get(plan.email.value)):
                plan.add(
                    "error",
                    "email",
                    "email_taken",
                    f"{user.full_name} ({_who(user)}) already uses this email.",
                )
            try:
                plan.admission_no = read_admission_no(values.get("admission_no", ""))
            except ValidationFailed as exc:
                plan.add("error", "admission_no", exc.code, exc.message)
            if plan.admission_no:
                if (first := numbers.get(plan.admission_no)) is not None:
                    plan.add(
                        "error",
                        "admission_no",
                        "duplicate_in_file",
                        f"Row {first} has the same admission number.",
                    )
                else:
                    numbers[plan.admission_no] = plan.number
                if (holder := ctx.by_admission.get(plan.admission_no)) is not None:
                    plan.add(
                        "error",
                        "admission_no",
                        "admission_no_taken",
                        f"{ctx.names.get(holder, 'Another student')} already has this "
                        "admission number.",
                    )
            if plan.full_name:
                self._possible_duplicate(ctx, plan, people)
            self._place(ctx, plan, values, planned_in_class)
            self._student_parents(ctx, plan, values, new_parent_rows)
            plans.append(plan)
        return plans

    @staticmethod
    def _possible_duplicate(
        ctx: _Context, plan: _RowPlan, people: dict[str, list[tuple[date | None, int]]]
    ) -> None:
        key = name_key(plan.full_name)
        for born, first in people[key]:
            if born is None or plan.date_of_birth is None or born == plan.date_of_birth:
                plan.add(
                    "warning",
                    "full_name",
                    "possible_duplicate",
                    f"Row {first} has a student with the same name. Check it isn't the same "
                    "child twice.",
                )
                break
        people[key].append((plan.date_of_birth, plan.number))
        for user_id in ctx.students_by_name.get(key, []):
            born = ctx.birthdays.get(user_id)
            if born is not None and plan.date_of_birth is not None and born != plan.date_of_birth:
                continue
            number = ctx.admission_of.get(user_id)
            plan.add(
                "warning",
                "full_name",
                "possible_duplicate",
                f"{ctx.names.get(user_id, plan.full_name)}"
                f"{f' ({number})' if number else ''} is already at the school"
                f"{' with the same date of birth' if born and plan.date_of_birth else ''}. "
                "Check this isn't the same student.",
            )
            break

    @staticmethod
    def _place(
        ctx: _Context,
        plan: _RowPlan,
        values: Mapping[str, str],
        planned: dict[UUID, int],
    ) -> None:
        text = clean(values.get("class", ""))
        if not text:
            return
        if not ctx.has_term:
            plan.add("error", "class", "no_current_term", "Set the current term to place students.")
            return
        found = ctx.classes.get(match_key(text), [])
        if not found:
            plan.add(
                "error",
                "class",
                "class_not_found",
                f"There is no class “{text}”. Pick one of the school's classes or leave it blank.",
            )
            return
        if len({c.id for c in found}) > 1:
            plan.add(
                "error",
                "class",
                "class_ambiguous",
                f"“{text}” matches more than one class. Use the class code.",
            )
            return
        school_class = found[0]
        if ctx.covers is not None and school_class.grade_level not in ctx.covers:
            plan.add(
                "error",
                "class",
                "other_section",
                f"{school_class.name} belongs to another section of the school.",
            )
            return
        current = ctx.class_counts.get(school_class.id, 0) + planned[school_class.id]
        if not school_class.has_room(current):
            plan.add(
                "error",
                "class",
                "class_full",
                f"{school_class.name} is full ({school_class.capacity} places).",
            )
            return
        planned[school_class.id] += 1
        plan.school_class = school_class

    def _student_parents(
        self,
        ctx: _Context,
        plan: _RowPlan,
        values: Mapping[str, str],
        new_parent_rows: dict[str, int],
    ) -> None:
        in_row: set[str] = set()
        for group, fixed in PARENT_GROUPS:
            label = group.capitalize()
            name = compose_name(values.get(f"{group}_name", ""), "", "", "")
            raw_email = values.get(f"{group}_email", "")
            raw_phone = values.get(f"{group}_phone", "")
            if not (name or clean(raw_email) or clean(raw_phone)):
                continue
            key = f"{group}_email"
            relationship = fixed
            if relationship is None:
                try:
                    relationship = read_relationship(values.get("guardian_relationship", ""))
                except ValidationFailed as exc:
                    plan.add(
                        "warning",
                        "guardian_relationship",
                        exc.code,
                        f"{exc.message} They will be linked as guardian.",
                    )
                    relationship = Relationship.GUARDIAN
            try:
                email = read_email(raw_email)
            except ValidationFailed as exc:
                plan.add("warning", key, exc.code, f"{label} not added: {exc.message}")
                continue
            if email is None:
                plan.add(
                    "warning",
                    key,
                    "parent_email_missing",
                    f"{label} not added: an email is needed to invite them.",
                )
                continue
            if email.value in in_row:
                plan.add(
                    "warning",
                    key,
                    "parent_repeated",
                    f"{label} has the same email as another parent on this row, so is added once.",
                )
                continue
            if plan.email is not None and email == plan.email:
                plan.add(
                    "warning",
                    key,
                    "parent_is_student",
                    f"{label} not added: that is the student's own email.",
                )
                continue
            in_row.add(email.value)
            phone: str | None = None
            try:
                phone = read_phone(raw_phone)
            except ValidationFailed as exc:
                plan.add("warning", f"{group}_phone", exc.code, f"{exc.message} Left blank.")
            existing = ctx.users_by_email.get(email.value)
            if existing is not None and PARENT not in existing.roles:
                plan.add(
                    "warning",
                    key,
                    "parent_email_taken",
                    f"{label} not linked: {email.value} belongs to {existing.full_name} "
                    f"({_who(existing)}). Link them from the student's page if they are a "
                    "parent too.",
                )
                continue
            if existing is not None:
                # Invited parents who haven't joined yet are linked too: they see the child once
                # they accept.
                plan.parents.append(_ParentPlan(relationship, email, name, phone, existing))
                continue
            if not name:
                plan.add(
                    "warning",
                    f"{group}_name",
                    "parent_name_missing",
                    f"{label} not added: add their name to invite them.",
                )
                continue
            first = new_parent_rows.get(email.value)
            parent = _ParentPlan(relationship, email, name, phone, None, first_row=first)
            if first is None:
                new_parent_rows[email.value] = plan.number
            plan.parents.append(parent)

    # staff

    def _check_staff(
        self,
        ctx: _Context,
        rows: Sequence[ImportRow],
        default_section_ids: Sequence[UUID],
        notices: list[Issue],
    ) -> list[_RowPlan]:
        plans: list[_RowPlan] = []
        emails: dict[str, int] = {}
        by_id = {s.id: s for s in ctx.sections}
        defaults = [by_id[i] for i in default_section_ids if i in by_id]
        if len(defaults) != len(set(default_section_ids)):
            raise ValidationFailed(
                "Pick sections of your school.", details={"field": "default_section_ids"}
            )
        for row in rows:
            plan = _RowPlan(number=row.number)
            values = row.values
            self._common(ctx, plan, values)
            self._email(ctx, plan, values, emails, required=True)
            if plan.email is not None and (user := ctx.users_by_email.get(plan.email.value)):
                plan.add(
                    "error",
                    "email",
                    "email_taken",
                    f"{user.full_name} ({_who(user)}) already uses this email. Change their "
                    "roles from their page instead.",
                )
            try:
                roles = read_roles(values.get("role", ""))
            except ValidationFailed as exc:
                plan.add("error", "role", exc.code, exc.message)
                roles = frozenset({STAFF_DEFAULT_ROLE})
            plan.roles = frozenset(r.value for r in roles)
            if roles & PRIVILEGED_ROLES and not ctx.can_assign:
                plan.add(
                    "error",
                    "role",
                    "role_needs_leader",
                    "Only school leaders can give the "
                    f"{_role_names(r.value for r in roles & PRIVILEGED_ROLES)} role.",
                )
            self._staff_sections(ctx, plan, values, defaults)
            plans.append(plan)
        if not plans:
            notices.append(_view_issue("error", "no_rows", "There are no rows to import."))
        return plans

    @staticmethod
    def _staff_sections(
        ctx: _Context, plan: _RowPlan, values: Mapping[str, str], defaults: list[Section]
    ) -> None:
        sectioned = bool(plan.roles & ctx.sectioned)
        text = clean(values.get("section", ""))
        chosen: list[Section] = []
        if text:
            for part in split_list(text):
                found = ctx.sections_by_key.get(match_key(part), [])
                if len(found) != 1:
                    plan.add(
                        "error",
                        "section",
                        "section_not_found",
                        f"There is no section “{part}”. Use one of: "
                        f"{', '.join(s.name for s in ctx.sections)}.",
                    )
                    return
                if found[0] not in chosen:
                    chosen.append(found[0])
        if not sectioned:
            if chosen:
                plan.add(
                    "info",
                    "section",
                    "whole_school_staff",
                    "This role serves the whole school, so the section is left out.",
                )
            return
        if not chosen:
            chosen = list(defaults)
        if not chosen and len(ctx.sections) == 1:
            chosen = list(ctx.sections)
        if not chosen:
            plan.add(
                "error",
                "section",
                "section_required",
                "Pick the section this person works in (a Section column, or one section for "
                "everyone).",
            )
            return
        try:
            check_fit(plan.roles, chosen)
        except ValidationFailed as exc:
            plan.add("error", "section", exc.code, exc.message)
            return
        plan.sections = chosen

    # parents

    def _check_parents(
        self, ctx: _Context, rows: Sequence[ImportRow], notices: list[Issue]
    ) -> list[_RowPlan]:
        if not ctx.can_link:
            raise PermissionDenied(
                "Linking parents to students needs a leader's rights.",
                details={"missing": [LINK]},
            )
        plans: list[_RowPlan] = []
        emails: dict[str, int] = {}
        planned: dict[UUID, set[UUID | str]] = defaultdict(set)
        for row in rows:
            plan = _RowPlan(number=row.number)
            values = row.values
            self._common(ctx, plan, values)
            self._email(ctx, plan, values, emails, required=True)
            if plan.email is not None and (user := ctx.users_by_email.get(plan.email.value)):
                if PARENT in user.roles:
                    plan.existing = user
                    plan.issues = [i for i in plan.issues if i.field != "full_name"]
                    plan.add(
                        "info",
                        "email",
                        "existing_parent",
                        f"{user.full_name} is already a parent here: their children below will "
                        "be linked.",
                    )
                else:
                    plan.add(
                        "error",
                        "email",
                        "email_taken",
                        f"{user.full_name} ({_who(user)}) already uses this email.",
                    )
            try:
                plan.relationship = read_relationship(values.get("relationship", ""))
            except ValidationFailed as exc:
                plan.add("warning", "relationship", exc.code, f"{exc.message} Guardian is used.")
            self._children(ctx, plan, values, planned)
            plans.append(plan)
        return plans

    @staticmethod
    def _children(
        ctx: _Context,
        plan: _RowPlan,
        values: Mapping[str, str],
        planned: dict[UUID, set[UUID | str]],
    ) -> None:
        items = split_list(values.get("children", ""))
        if not items:
            plan.add(
                "warning",
                "children",
                "no_children",
                "No children listed: the parent won't see anything until a child is linked.",
            )
            return
        parent_key: UUID | str = (
            plan.existing.id
            if plan.existing
            else plan.email.value
            if plan.email
            else f"row-{plan.number}"
        )
        for item in items:
            student_id: UUID | None = None
            try:
                number = read_admission_no(item)
            except ValidationFailed:
                number = None
            if number is not None:
                student_id = ctx.by_admission.get(number)
            if student_id is None:
                same = ctx.students_by_name.get(name_key(item), [])
                if len(same) > 1:
                    plan.add(
                        "error",
                        "children",
                        "child_ambiguous",
                        f"More than one student is called “{item}”. Use the admission number.",
                    )
                    continue
                student_id = same[0] if same else None
            if student_id is None or student_id not in ctx.names:
                plan.add(
                    "error",
                    "children",
                    "child_not_found",
                    f"No student has the admission number or name “{item}”. Import students "
                    "first, or check the number.",
                )
                continue
            if any(sid == student_id for sid, _ in plan.children):
                continue
            label = ctx.names[student_id]
            if number := ctx.admission_of.get(student_id):
                label = f"{label} ({number})"
            current = ctx.guardians.get(student_id, set())
            if plan.existing is not None and plan.existing.id in current:
                plan.add("info", "children", "already_linked", f"Already linked to {label}.")
                continue
            others = {p for p in planned[student_id] if p != parent_key}
            if len(current) + len(others) + 1 > MAX_GUARDIANS_PER_STUDENT:
                plan.add(
                    "error",
                    "children",
                    "too_many_guardians",
                    f"{label} would have more than {MAX_GUARDIANS_PER_STUDENT} linked parents.",
                )
                continue
            planned[student_id].add(parent_key)
            plan.children.append((student_id, label))

    # ---- step 4: save ---------------------------------------------------------------------

    def _password(self) -> str:
        raw = self._secrets.code_from_alphabet(_ALPHABET, 12)
        return f"{raw[:4]}-{raw[4:8]}-{raw[8:]}"

    async def commit(
        self,
        actor: Principal,
        kind: ImportKind,
        rows: Sequence[ImportRow],
        *,
        import_id: UUID,
        file_name: str,
        default_section_ids: Sequence[UUID] = (),
    ) -> CommitView:
        self._allowed(actor)
        self._check_size(rows)
        tenant_id = actor.school_tenant_id
        # Check first without holding a write transaction, then hash the students' one-time
        # passwords (slow by design), then check again and save in one transaction.
        async with self._uow_factory(Scope.tenant(tenant_id), read_only=True) as uow:
            plans, notices = await self._plan(uow, actor, kind, rows, default_section_ids)
        self._refuse_errors(kind, plans, notices)
        passwords: list[tuple[str, str]] = []
        if kind is ImportKind.STUDENTS:
            limit = asyncio.Semaphore(_HASHING)

            async def one() -> tuple[str, str]:
                password = self._password()
                async with limit:
                    return password, await self._hasher.hash(password)

            passwords = list(await asyncio.gather(*(one() for _ in plans)))

        now = self._clock.now()
        async with self._uow_factory(Scope.tenant(tenant_id)) as uow:
            plans, notices = await self._plan(uow, actor, kind, rows, default_section_ids)
            self._refuse_errors(kind, plans, notices)
            tenant = await uow.tenants.get(tenant_id)
            if tenant is None:
                raise NotFound("School not found.")
            saver = _Saver(self, uow, actor, now, import_id, tenant.name, tenant.slug.value)
            if kind is ImportKind.STUDENTS:
                await saver.students(plans, passwords, ctx_session=await self._session_id(uow))
            elif kind is ImportKind.STAFF:
                await saver.staff(plans)
            else:
                await saver.parents(plans)
            created = saver.students_created + saver.staff_invited + saver.parents_invited
            if not await uow.people_imports.add(
                PeopleImportRecord(
                    tenant_id=tenant_id,
                    id=import_id,
                    kind=kind,
                    created_by=actor.user_id,
                    created_at=now,
                    file_name=clean(file_name)[:200] or "import",
                    rows=len(plans),
                    people_created=created,
                    links_added=saver.links_added,
                    enrolled=saver.enrolled,
                )
            ):
                raise Conflict("This import was already saved.", code="import_already_saved")
            uow.audit(
                audit.by(
                    actor,
                    "people.imported",
                    target_type="school",
                    target_id=tenant_id,
                    import_id=str(import_id),
                    kind=kind.value,
                    file_name=clean(file_name)[:200],
                    rows=len(plans),
                    people_created=created,
                    links_added=saver.links_added,
                    enrolled=saver.enrolled,
                )
            )
            await uow.commit()
        return CommitView(
            import_id=import_id,
            kind=kind.value,
            students_created=saver.students_created,
            staff_invited=saver.staff_invited,
            parents_invited=saver.parents_invited,
            links_added=saver.links_added,
            enrolled=saver.enrolled,
            credentials=saver.credentials,
        )

    @staticmethod
    async def _session_id(uow: UnitOfWork) -> UUID | None:
        term = await uow.academics.current_term()
        return term.session_id if term else None

    def _refuse_errors(self, kind: ImportKind, plans: list[_RowPlan], notices: list[Issue]) -> None:
        if any(p.has_errors for p in plans) or any(n.level == "error" for n in notices):
            view = self._preview_view(kind, plans, notices)
            raise ValidationFailed(
                f"{view.errors} row{'s' if view.errors != 1 else ''} still "
                f"{'have' if view.errors != 1 else 'has'} errors. Fix or leave them out, then "
                "save again. Nothing was saved.",
                code="rows_have_errors",
                details={
                    "rows": [
                        {
                            "number": c.number,
                            "issues": [
                                {"field": i.field, "code": i.code, "message": i.message}
                                for i in c.issues
                                if i.level == "error"
                            ],
                        }
                        for c in view.rows
                        if c.status == "error"
                    ][:200],
                    "notices": [n.message for n in notices if n.level == "error"],
                },
            )

    async def history(self, actor: Principal, *, limit: int = 20) -> list[ImportHistoryView]:
        self._allowed(actor)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            records = await uow.people_imports.recent(min(max(limit, 1), 100))
            names = await uow.users.school_names({r.created_by for r in records})
        return [
            ImportHistoryView(
                id=r.id,
                kind=r.kind.value,
                file_name=r.file_name,
                created_by=names.get(r.created_by, ""),
                created_at=r.created_at,
                rows=r.rows,
                people_created=r.people_created,
                links_added=r.links_added,
                enrolled=r.enrolled,
            )
            for r in records
        ]


class _Saver:
    """Writes valid plans inside one transaction, auditing each person as a single add would."""

    def __init__(
        self,
        owner: PeopleImport,
        uow: UnitOfWork,
        actor: Principal,
        now: datetime,
        import_id: UUID,
        school_name: str,
        school_slug: str,
    ) -> None:
        self._o = owner
        self._uow = uow
        self._actor = actor
        self._now = now
        self._import = str(import_id)
        self._school = (school_name, school_slug)
        self._tenant = actor.school_tenant_id
        self.students_created = 0
        self.staff_invited = 0
        self.parents_invited = 0
        self.links_added = 0
        self.enrolled = 0
        self.credentials: list[CredentialView] = []
        self._parents: dict[str, UserAccount] = {}

    async def _profile(
        self,
        user: UserAccount,
        plan: _RowPlan,
        *,
        admission_no: str | None = None,
        phone: str | None = None,
    ) -> None:
        phone = phone if phone is not None else plan.phone
        if not (admission_no or plan.gender or plan.date_of_birth or phone or plan.address):
            return
        profile = PersonProfile(tenant_id=self._tenant, user_id=user.id, updated_at=self._now)
        profile.update(
            admission_no=admission_no,
            gender=plan.gender,
            date_of_birth=plan.date_of_birth,
            phone=phone,
            address=plan.address,
            now=self._now,
        )
        await self._uow.profiles.save(profile)

    async def _invite(
        self,
        *,
        email: EmailAddress,
        full_name: str,
        roles: frozenset[str],
        sections: list[Section],
    ) -> UserAccount:
        uow = self._uow
        user = UserAccount.create(
            realm=Realm.SCHOOL,
            tenant_id=self._tenant,
            email=email,
            full_name=full_name,
            password_hash=_UNUSABLE_PASSWORD,
            roles=roles,
            status=UserStatus.PENDING,
            now=self._now,
        )
        await uow.users.add(user)
        uow.track(user)
        if sections:
            await uow.sections.assign(
                user.id, {s.id for s in sections}, by=self._actor.user_id, now=self._now
            )
        token = self._o._secrets.token()
        await uow.invites.add(
            UserInvite.issue(
                tenant_id=self._tenant,
                user_id=user.id,
                token_hash=self._o._secret_hasher.hash(token),
                now=self._now,
            )
        )
        uow.publish(
            UserInvited(
                tenant_id=self._tenant,
                user_id=user.id,
                email=email.value,
                full_name=user.full_name,
                school_name=self._school[0],
                school_slug=self._school[1],
                token=token,
            )
        )
        uow.audit(
            audit.by(
                self._actor,
                "school_user.invited",
                target_type=_TARGET,
                target_id=user.id,
                roles=sorted(roles),
                capabilities=[],
                sections=sorted(s.name for s in sections),
                import_id=self._import,
            )
        )
        return user

    async def _link(self, parent: UserAccount, student_id: UUID, kind: Relationship) -> None:
        uow = self._uow
        student = await uow.users.get(student_id)
        if student is None:
            raise NotFound("Person not found.")
        existing = await uow.guardians.guardians_of(student_id)
        if any(g.parent_id == parent.id for g in existing):
            return
        link = GuardianLink.create(
            parent=parent,
            student=student,
            relationship=kind,
            existing_count=len(existing),
            by=self._actor.user_id,
            now=self._now,
        )
        if not await uow.guardians.add(link):
            return
        self.links_added += 1
        uow.audit(
            audit.by(
                self._actor,
                "identity.guardian_linked",
                target_type=_TARGET,
                target_id=student_id,
                parent_id=str(parent.id),
                relationship=kind.value,
                import_id=self._import,
            )
        )

    async def students(
        self,
        plans: list[_RowPlan],
        passwords: list[tuple[str, str]],
        *,
        ctx_session: UUID | None,
    ) -> None:
        uow = self._uow
        for plan, (password, password_hash) in zip(plans, passwords, strict=True):
            number = plan.admission_no or await issue_admission_no(uow, self._now.date())
            user = UserAccount.create(
                realm=Realm.SCHOOL,
                tenant_id=self._tenant,
                email=plan.email,
                full_name=plan.full_name,
                password_hash=password_hash,
                roles=frozenset({STUDENT}),
                status=UserStatus.ACTIVE,
                now=self._now,
            )
            await uow.users.add(user)
            uow.track(user)
            await self._profile(user, plan, admission_no=number)
            self.students_created += 1
            uow.audit(
                audit.by(
                    self._actor,
                    "people.student_added",
                    target_type=_TARGET,
                    target_id=user.id,
                    admission_no=number,
                    with_email=plan.email is not None,
                    import_id=self._import,
                )
            )
            if plan.school_class is not None and ctx_session is not None:
                await uow.academics.add_enrolment(
                    Enrolment.create(
                        tenant_id=self._tenant,
                        student_id=user.id,
                        class_id=plan.school_class.id,
                        session_id=ctx_session,
                        now=self._now,
                    )
                )
                self.enrolled += 1
                uow.audit(
                    audit.by(
                        self._actor,
                        "academics.student_enrolled",
                        target_type="student",
                        target_id=user.id,
                        class_id=str(plan.school_class.id),
                        class_code=plan.school_class.code,
                        session_id=str(ctx_session),
                        import_id=self._import,
                    )
                )
            for parent_plan in plan.parents:
                parent = parent_plan.existing or self._parents.get(parent_plan.email.value)
                if parent is None:
                    parent = await self._invite(
                        email=parent_plan.email,
                        full_name=parent_plan.name,
                        roles=frozenset({PARENT}),
                        sections=[],
                    )
                    await self._profile(parent, _RowPlan(number=0), phone=parent_plan.phone)
                    self._parents[parent_plan.email.value] = parent
                    self.parents_invited += 1
                await self._link(parent, user.id, parent_plan.relationship)
            self.credentials.append(
                CredentialView(
                    number=plan.number,
                    full_name=user.full_name,
                    admission_no=number,
                    sign_in_with=number,
                    temporary_password=password,
                    class_name=plan.school_class.name if plan.school_class else None,
                )
            )

    async def staff(self, plans: list[_RowPlan]) -> None:
        for plan in plans:
            assert plan.email is not None  # checked: staff need an email
            user = await self._invite(
                email=plan.email, full_name=plan.full_name, roles=plan.roles, sections=plan.sections
            )
            await self._profile(user, plan)
            self.staff_invited += 1

    async def parents(self, plans: list[_RowPlan]) -> None:
        for plan in plans:
            parent = plan.existing
            if parent is None:
                assert plan.email is not None  # checked: parents need an email
                parent = await self._invite(
                    email=plan.email,
                    full_name=plan.full_name,
                    roles=frozenset({PARENT}),
                    sections=[],
                )
                await self._profile(parent, plan)
                self.parents_invited += 1
            for student_id, _ in plan.children:
                await self._link(parent, student_id, plan.relationship)


__all__ = [
    "CommitView",
    "CredentialView",
    "FieldView",
    "ImportHistoryView",
    "ImportRow",
    "Issue",
    "PeopleImport",
    "PreviewView",
    "RowCheck",
    "SheetView",
]
