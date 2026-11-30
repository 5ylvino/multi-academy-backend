"""The school library.

Staff with ``library:manage`` (school admin, admin staff, or anyone granted it) keep the
catalogue, add and withdraw copies, and lend, renew and take back books by scanning the copy's
accession code. Everyone with ``library:read`` searches the catalogue; borrowers see their own
loans and parents their children's. A worker reminds borrowers (and a student's parents) once a
week while a book is overdue.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from uuid import UUID

from app.domain.communication.inbox import Notification, NotificationKind
from app.domain.identity.roles import Realm, SchoolRole
from app.domain.identity.user import UserStatus
from app.domain.library.catalogue import Book, Copy, CopyStatus, clean_accession
from app.domain.library.loans import LendingRules, Loan, LoanStatus, check_may_borrow
from app.domain.shared.errors import Conflict, NotFound, PermissionDenied, ValidationFailed
from app.domain.shared.value_objects import Page
from app.use_cases.shared import audit
from app.use_cases.shared.ports import Clock, SchoolTime, Scope, UnitOfWork, UnitOfWorkFactory
from app.use_cases.shared.principal import Principal

MANAGE = "library:manage"
READ = "library:read"
MAX_COPIES = 200
MAX_PAGE = 100


@dataclass(frozen=True, slots=True)
class BookInput:
    title: str
    authors: str | None = None
    isbn: str | None = None
    publisher: str | None = None
    year: int | None = None
    category: str | None = None
    school_level: str | None = None
    shelf: str | None = None


@dataclass(frozen=True, slots=True)
class CopyView:
    id: UUID
    accession: str
    status: str
    note: str | None
    due_on: date | None
    borrower_id: UUID | None
    borrower_name: str | None


@dataclass(frozen=True, slots=True)
class BookView:
    id: UUID
    title: str
    authors: str | None
    isbn: str | None
    publisher: str | None
    year: int | None
    category: str | None
    school_level: str | None
    shelf: str | None
    active: bool
    copies: int
    available: int
    copy_list: list[CopyView] | None = None


@dataclass(frozen=True, slots=True)
class LoanView:
    id: UUID
    book_id: UUID
    title: str
    copy_id: UUID
    accession: str
    borrower_id: UUID
    borrower_name: str | None
    issued_at: datetime
    due_on: date
    overdue: bool
    renewals: int
    status: str
    returned_at: datetime | None


@dataclass(frozen=True, slots=True)
class RulesView:
    loan_days: int
    student_limit: int
    staff_limit: int


def _book_view(b: Book, counts: tuple[int, int], copies: list[CopyView] | None = None) -> BookView:
    return BookView(
        id=b.id,
        title=b.title,
        authors=b.authors,
        isbn=b.isbn,
        publisher=b.publisher,
        year=b.year,
        category=b.category,
        school_level=b.school_level,
        shelf=b.shelf,
        active=b.active,
        copies=counts[0],
        available=counts[1],
        copy_list=copies,
    )


async def _loan_views(uow: UnitOfWork, loans: list[Loan], today: date) -> list[LoanView]:
    books = {i: await uow.library.get_book(i) for i in {n.book_id for n in loans}}
    copies = {i: await uow.library.get_copy(i) for i in {n.copy_id for n in loans}}
    names = await uow.users.school_names({n.borrower_id for n in loans})
    out = []
    for n in loans:
        book, copy = books.get(n.book_id), copies.get(n.copy_id)
        out.append(
            LoanView(
                id=n.id,
                book_id=n.book_id,
                title=book.title if book else "",
                copy_id=n.copy_id,
                accession=copy.accession if copy else "",
                borrower_id=n.borrower_id,
                borrower_name=names.get(n.borrower_id),
                issued_at=n.issued_at,
                due_on=n.due_on,
                overdue=n.overdue(today),
                renewals=n.renewals,
                status=n.status.value,
                returned_at=n.returned_at,
            )
        )
    return out


class Library:
    def __init__(
        self, *, uow_factory: UnitOfWorkFactory, clock: Clock, school_time: SchoolTime
    ) -> None:
        self._uow_factory = uow_factory
        self._clock = clock
        self._school_time = school_time

    async def _today(self, tenant_id: UUID) -> date:
        return (await self._school_time.now_local(tenant_id)).date()

    # ---- rules ---------------------------------------------------------------------------------

    async def rules(self, actor: Principal) -> RulesView:
        actor.require_realm(Realm.SCHOOL)
        actor.require(READ)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            r = await uow.library.rules()
        return RulesView(
            loan_days=r.loan_days, student_limit=r.student_limit, staff_limit=r.staff_limit
        )

    async def set_rules(
        self, actor: Principal, *, loan_days: int, student_limit: int, staff_limit: int
    ) -> RulesView:
        actor.require_realm(Realm.SCHOOL)
        actor.require(MANAGE)
        rules = LendingRules(
            loan_days=loan_days, student_limit=student_limit, staff_limit=staff_limit
        )
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            before = await uow.library.rules()
            await uow.library.save_rules(rules)
            uow.audit(
                audit.by(
                    actor,
                    "library.rules_changed",
                    target_type="library",
                    target_id=actor.school_tenant_id,
                    before={
                        "loan_days": before.loan_days,
                        "student_limit": before.student_limit,
                        "staff_limit": before.staff_limit,
                    },
                    after={
                        "loan_days": loan_days,
                        "student_limit": student_limit,
                        "staff_limit": staff_limit,
                    },
                )
            )
            await uow.commit()
        return RulesView(loan_days=loan_days, student_limit=student_limit, staff_limit=staff_limit)

    # ---- catalogue -----------------------------------------------------------------------------

    async def add_book(
        self,
        actor: Principal,
        data: BookInput,
        *,
        copies: int = 0,
        accessions: list[str] | None = None,
    ) -> BookView:
        actor.require_realm(Realm.SCHOOL)
        actor.require(MANAGE)
        now = self._clock.now()
        book = Book.new(
            tenant_id=actor.school_tenant_id,
            title=data.title,
            authors=data.authors,
            isbn=data.isbn,
            publisher=data.publisher,
            year=data.year,
            category=data.category,
            school_level=data.school_level,
            shelf=data.shelf,
            now=now,
        )
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            await uow.library.add_book(book)
            made = await self._make_copies(uow, book, copies, accessions, now)
            uow.audit(
                audit.by(
                    actor,
                    "library.book_added",
                    target_type="library_book",
                    target_id=book.id,
                    title=book.title,
                    isbn=book.isbn,
                    copies=[c.accession for c in made],
                )
            )
            await uow.commit()
        views = [_copy_view(c) for c in made]
        return _book_view(book, (len(made), len(made)), views)

    async def update_book(self, actor: Principal, book_id: UUID, data: BookInput) -> BookView:
        actor.require_realm(Realm.SCHOOL)
        actor.require(MANAGE)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            book = await uow.library.get_book(book_id, for_update=True)
            if book is None:
                raise NotFound("Book not found.")
            book.change(
                title=data.title,
                authors=data.authors,
                isbn=data.isbn,
                publisher=data.publisher,
                year=data.year,
                category=data.category,
                school_level=data.school_level,
                shelf=data.shelf,
                now=self._clock.now(),
            )
            await uow.library.save_book(book)
            uow.audit(
                audit.by(
                    actor,
                    "library.book_updated",
                    target_type="library_book",
                    target_id=book.id,
                    title=book.title,
                )
            )
            counts = (await uow.library.copy_counts([book.id])).get(book.id, (0, 0))
            await uow.commit()
        return _book_view(book, counts)

    async def add_copies(
        self,
        actor: Principal,
        book_id: UUID,
        *,
        count: int = 0,
        accessions: list[str] | None = None,
    ) -> BookView:
        actor.require_realm(Realm.SCHOOL)
        actor.require(MANAGE)
        if not count and not accessions:
            raise ValidationFailed("Add at least one copy.", details={"field": "count"})
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            book = await uow.library.get_book(book_id, for_update=True)
            if book is None or not book.active:
                raise NotFound("Book not found.")
            made = await self._make_copies(uow, book, count, accessions, self._clock.now())
            uow.audit(
                audit.by(
                    actor,
                    "library.copies_added",
                    target_type="library_book",
                    target_id=book.id,
                    copies=[c.accession for c in made],
                )
            )
            view = await self._full(uow, book)
            await uow.commit()
        return view

    async def withdraw_copy(self, actor: Principal, copy_id: UUID, reason: str) -> CopyView:
        actor.require_realm(Realm.SCHOOL)
        actor.require(MANAGE)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            copy = await uow.library.get_copy(copy_id, for_update=True)
            if copy is None:
                raise NotFound("Copy not found.")
            copy.withdraw(reason)
            await uow.library.save_copy(copy)
            uow.audit(
                audit.by(
                    actor,
                    "library.copy_withdrawn",
                    target_type="library_copy",
                    target_id=copy.id,
                    accession=copy.accession,
                    reason=copy.note,
                )
            )
            await uow.commit()
        return _copy_view(copy)

    async def retire_book(self, actor: Principal, book_id: UUID) -> BookView:
        """Take a title out of the catalogue. Its copies must all be back or withdrawn."""
        actor.require_realm(Realm.SCHOOL)
        actor.require(MANAGE)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            book = await uow.library.get_book(book_id, for_update=True)
            if book is None:
                raise NotFound("Book not found.")
            copies = await uow.library.copies_of(book.id)
            if any(c.status is CopyStatus.ON_LOAN for c in copies):
                raise Conflict("Some copies are still out on loan.", code="copy_on_loan")
            now = self._clock.now()
            for c in copies:
                if c.status is CopyStatus.AVAILABLE:
                    c.withdraw("Title retired")
                    await uow.library.save_copy(c)
            book.active = False
            book.updated_at = now
            await uow.library.save_book(book)
            uow.audit(
                audit.by(
                    actor,
                    "library.book_retired",
                    target_type="library_book",
                    target_id=book.id,
                    title=book.title,
                )
            )
            await uow.commit()
        return _book_view(book, (0, 0))

    async def search(
        self,
        actor: Principal,
        *,
        q: str | None,
        category: str | None,
        level: str | None,
        cursor: str | None,
        limit: int = 50,
    ) -> Page[BookView]:
        actor.require_realm(Realm.SCHOOL)
        actor.require(READ)
        if q is not None and len(q) > 200:
            raise ValidationFailed("Search for at most 200 characters.", details={"field": "q"})
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            page = await uow.library.search(
                q=q,
                category=category,
                level=level,
                cursor=cursor,
                limit=max(1, min(limit, MAX_PAGE)),
            )
            counts = await uow.library.copy_counts([b.id for b in page.items])
        return Page(
            items=[_book_view(b, counts.get(b.id, (0, 0))) for b in page.items],
            next_cursor=page.next_cursor,
        )

    async def get_book(self, actor: Principal, book_id: UUID) -> BookView:
        actor.require_realm(Realm.SCHOOL)
        actor.require(READ)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            book = await uow.library.get_book(book_id)
            if book is None or (not book.active and not actor.permissions.allows(MANAGE)):
                raise NotFound("Book not found.")
            return await self._full(uow, book, borrowers=actor.permissions.allows(MANAGE))

    # ---- lending -------------------------------------------------------------------------------

    async def issue(
        self,
        actor: Principal,
        *,
        accession: str,
        borrower_id: UUID,
        due_on: date | None = None,
    ) -> LoanView:
        actor.require_realm(Realm.SCHOOL)
        actor.require(MANAGE)
        tenant_id = actor.school_tenant_id
        today = await self._today(tenant_id)
        async with self._uow_factory(Scope.tenant(tenant_id)) as uow:
            borrower = await uow.users.get(borrower_id)
            if (
                borrower is None
                or borrower.status is not UserStatus.ACTIVE
                or borrower.roles <= {SchoolRole.PARENT.value}
            ):
                raise ValidationFailed(
                    "Lend to a student or member of staff.", details={"field": "borrower_id"}
                )
            copy = await uow.library.copy_by_accession(clean_accession(accession), for_update=True)
            if copy is None:
                raise NotFound("No copy has this accession code.", code="copy_not_found")
            rules = await uow.library.rules()
            open_loans, overdue = await uow.library.borrower_load(borrower_id, today)
            student = SchoolRole.STUDENT.value in borrower.roles
            check_may_borrow(
                open_loans=open_loans,
                overdue=overdue,
                limit=rules.student_limit if student else rules.staff_limit,
            )
            copy.lend()
            loan = Loan.issue(
                tenant_id=tenant_id,
                copy_id=copy.id,
                book_id=copy.book_id,
                borrower_id=borrower_id,
                by=actor.user_id,
                now=self._clock.now(),
                today=today,
                due_on=due_on,
                rules=rules,
            )
            await uow.library.save_copy(copy)
            await uow.library.add_loan(loan)
            uow.audit(
                audit.by(
                    actor,
                    "library.book_lent",
                    target_type="library_loan",
                    target_id=loan.id,
                    accession=copy.accession,
                    borrower_id=str(borrower_id),
                    due_on=loan.due_on.isoformat(),
                )
            )
            (view,) = await _loan_views(uow, [loan], today)
            await uow.commit()
        return view

    async def take_back(self, actor: Principal, *, accession: str) -> LoanView:
        """Return a copy by scanning it."""
        actor.require_realm(Realm.SCHOOL)
        actor.require(MANAGE)
        tenant_id = actor.school_tenant_id
        today = await self._today(tenant_id)
        async with self._uow_factory(Scope.tenant(tenant_id)) as uow:
            copy = await uow.library.copy_by_accession(clean_accession(accession), for_update=True)
            if copy is None:
                raise NotFound("No copy has this accession code.", code="copy_not_found")
            loan = await uow.library.open_loan_of(copy.id, for_update=True)
            if loan is None:
                raise Conflict("This copy isn't out on loan.", code="not_on_loan")
            late_days = max(0, (today - loan.due_on).days)
            loan.give_back(by=actor.user_id, now=self._clock.now())
            copy.shelve()
            await uow.library.save_loan(loan)
            await uow.library.save_copy(copy)
            uow.audit(
                audit.by(
                    actor,
                    "library.book_returned",
                    target_type="library_loan",
                    target_id=loan.id,
                    accession=copy.accession,
                    borrower_id=str(loan.borrower_id),
                    days_late=late_days,
                )
            )
            (view,) = await _loan_views(uow, [loan], today)
            await uow.commit()
        return view

    async def renew(self, actor: Principal, loan_id: UUID) -> LoanView:
        """Librarians renew any loan; borrowers may renew their own."""
        actor.require_realm(Realm.SCHOOL)
        actor.require(READ)
        tenant_id = actor.school_tenant_id
        today = await self._today(tenant_id)
        async with self._uow_factory(Scope.tenant(tenant_id)) as uow:
            loan = await uow.library.get_loan(loan_id, for_update=True)
            if loan is None:
                raise NotFound("Loan not found.")
            if loan.borrower_id != actor.user_id and not actor.permissions.allows(MANAGE):
                raise NotFound("Loan not found.")
            loan.renew(today=today, rules=await uow.library.rules())
            await uow.library.save_loan(loan)
            uow.audit(
                audit.by(
                    actor,
                    "library.loan_renewed",
                    target_type="library_loan",
                    target_id=loan.id,
                    due_on=loan.due_on.isoformat(),
                    renewals=loan.renewals,
                )
            )
            (view,) = await _loan_views(uow, [loan], today)
            await uow.commit()
        return view

    async def mark_lost(self, actor: Principal, loan_id: UUID) -> LoanView:
        actor.require_realm(Realm.SCHOOL)
        actor.require(MANAGE)
        tenant_id = actor.school_tenant_id
        today = await self._today(tenant_id)
        async with self._uow_factory(Scope.tenant(tenant_id)) as uow:
            loan = await uow.library.get_loan(loan_id, for_update=True)
            if loan is None:
                raise NotFound("Loan not found.")
            copy = await uow.library.get_copy(loan.copy_id, for_update=True)
            loan.lose(by=actor.user_id, now=self._clock.now())
            await uow.library.save_loan(loan)
            if copy is not None:
                copy.lose()
                await uow.library.save_copy(copy)
            uow.audit(
                audit.by(
                    actor,
                    "library.book_lost",
                    target_type="library_loan",
                    target_id=loan.id,
                    accession=copy.accession if copy else None,
                    borrower_id=str(loan.borrower_id),
                )
            )
            (view,) = await _loan_views(uow, [loan], today)
            await uow.commit()
        return view

    async def loans(
        self,
        actor: Principal,
        *,
        borrower_id: UUID | None,
        status: LoanStatus | None,
        overdue: bool,
        cursor: str | None,
        limit: int = 50,
    ) -> Page[LoanView]:
        actor.require_realm(Realm.SCHOOL)
        actor.require(MANAGE)
        tenant_id = actor.school_tenant_id
        today = await self._today(tenant_id)
        async with self._uow_factory(Scope.tenant(tenant_id), read_only=True) as uow:
            page = await uow.library.loans(
                borrower_ids={borrower_id} if borrower_id else None,
                status=status,
                overdue_on=today if overdue else None,
                cursor=cursor,
                limit=max(1, min(limit, MAX_PAGE)),
            )
            items = await _loan_views(uow, page.items, today)
        return Page(items=items, next_cursor=page.next_cursor)

    async def my_loans(self, actor: Principal, *, student_id: UUID | None) -> list[LoanView]:
        """Your open and recent loans, or (for a parent) a child's."""
        actor.require_realm(Realm.SCHOOL)
        actor.require(READ)
        tenant_id = actor.school_tenant_id
        today = await self._today(tenant_id)
        async with self._uow_factory(Scope.tenant(tenant_id), read_only=True) as uow:
            who = actor.user_id
            if student_id is not None and student_id != actor.user_id:
                if (
                    SchoolRole.PARENT.value not in actor.roles
                    or not await uow.guardians.is_guardian(actor.user_id, student_id)
                ):
                    raise PermissionDenied("You can only see your own child's loans.")
                who = student_id
            page = await uow.library.loans(
                borrower_ids={who}, status=None, overdue_on=None, cursor=None, limit=MAX_PAGE
            )
            items = await _loan_views(uow, page.items, today)
        # Open loans first, soonest due first; then the history.
        items.sort(key=lambda v: (v.status != LoanStatus.OPEN.value, v.due_on))
        return items

    async def remind_overdue(self, *, limit: int = 500) -> int:
        """Weekly notice to each borrower with an overdue book, and to a student's parents.
        Safe on several workers at once (each loan is locked and re-checked)."""
        utc_today = self._clock.now().date()
        async with self._uow_factory(Scope.platform_wide(), read_only=True) as uow:
            # One day of slack: a school ahead of UTC may already be on the next day.
            candidates = await uow.library.due_for_reminder(utc_today + timedelta(days=1), limit)
        sent = 0
        for stale in candidates:
            today = await self._today(stale.tenant_id)
            async with self._uow_factory(Scope.tenant(stale.tenant_id)) as uow:
                loan = await uow.library.get_loan(stale.id, for_update=True)
                if loan is None or not loan.overdue(today):
                    continue
                if loan.reminded_on is not None and (today - loan.reminded_on).days < 7:
                    continue
                book = await uow.library.get_book(loan.book_id)
                title = book.title if book else "a library book"
                days = (today - loan.due_on).days
                people = {loan.borrower_id} | {
                    g.parent_id for g in await uow.guardians.guardians_of(loan.borrower_id)
                }
                now = self._clock.now()
                await uow.communication.notify(
                    [
                        Notification.new(
                            tenant_id=loan.tenant_id,
                            user_id=person,
                            kind=NotificationKind.GENERAL,
                            title=f"Library book overdue: {title}",
                            body=(
                                f"Due back on {loan.due_on:%d %b %Y}, {days} "
                                f"day{'s' if days != 1 else ''} ago. Please return it to the "
                                "library."
                            ),
                            link_type="library_loan",
                            link_id=loan.id,
                            now=now,
                        )
                        for person in sorted(people)
                    ]
                )
                loan.reminded_on = today
                await uow.library.save_loan(loan)
                # audit: not needed. An automatic reminder; the notice itself is the record.
                await uow.commit()
                sent += 1
        return sent

    # ---- helpers -------------------------------------------------------------------------------

    @staticmethod
    async def _make_copies(
        uow: UnitOfWork,
        book: Book,
        count: int,
        accessions: list[str] | None,
        now: datetime,
    ) -> list[Copy]:
        codes = [clean_accession(a) for a in accessions or []]
        if len(set(codes)) != len(codes):
            raise ValidationFailed(
                "Each accession code appears once.", details={"field": "accessions"}
            )
        if count < 0 or count + len(codes) > MAX_COPIES:
            raise ValidationFailed(
                f"Add at most {MAX_COPIES} copies at a time.", details={"field": "count"}
            )
        for _ in range(count):
            codes.append(f"LIB-{await uow.library.next_accession():06d}")
        copies = [
            Copy.new(tenant_id=book.tenant_id, book_id=book.id, accession=code, now=now)
            for code in codes
        ]
        if copies:
            await uow.library.add_copies(copies)
        return copies

    @staticmethod
    async def _full(uow: UnitOfWork, book: Book, *, borrowers: bool = True) -> BookView:
        copies = await uow.library.copies_of(book.id)
        views = []
        for c in copies:
            loan = await uow.library.open_loan_of(c.id) if c.status is CopyStatus.ON_LOAN else None
            name = None
            if loan is not None and borrowers:
                name = (await uow.users.school_names({loan.borrower_id})).get(loan.borrower_id)
            views.append(
                CopyView(
                    id=c.id,
                    accession=c.accession,
                    status=c.status.value,
                    note=c.note,
                    due_on=loan.due_on if loan else None,
                    borrower_id=loan.borrower_id if loan and borrowers else None,
                    borrower_name=name,
                )
            )
        held = [c for c in copies if c.status in (CopyStatus.AVAILABLE, CopyStatus.ON_LOAN)]
        available = sum(1 for c in copies if c.status is CopyStatus.AVAILABLE)
        return _book_view(book, (len(held), available), views)


def _copy_view(c: Copy) -> CopyView:
    return CopyView(
        id=c.id,
        accession=c.accession,
        status=c.status.value,
        note=c.note,
        due_on=None,
        borrower_id=None,
        borrower_name=None,
    )


__all__ = ["BookInput", "BookView", "CopyView", "Library", "LoanView", "RulesView"]
