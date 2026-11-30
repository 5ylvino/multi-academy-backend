from __future__ import annotations

from datetime import UTC, date, datetime
from uuid import uuid4

import pytest

from app.domain.identity.profile import (
    Gender,
    PersonProfile,
    check_birthday,
    clean_admission_no,
    issued_admission_no,
    normalise_phone,
)
from app.domain.identity.roles import Realm
from app.domain.identity.user import UserAccount
from app.domain.shared.errors import ValidationFailed
from app.domain.shared.value_objects import EmailAddress

NOW = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("0803 123 4567", "+2348031234567"),
        ("(0803)-123-4567", "+2348031234567"),
        ("2348031234567", "+2348031234567"),
        ("+44 20 7946 0958", "+442079460958"),
        ("0044 20 7946 0958", "+442079460958"),
        ("  ", None),
        (None, None),
    ],
)
def test_phone_numbers_become_international(raw: str | None, clean: str | None) -> None:
    assert normalise_phone(raw) == clean


@pytest.mark.parametrize("bad", ["12ab", "803123", "8031234567", "+1234567890123456"])
def test_bad_phone_numbers(bad: str) -> None:
    with pytest.raises(ValidationFailed):
        normalise_phone(bad)


def test_admission_numbers() -> None:
    assert clean_admission_no(" ss/2019/07 ") == "SS/2019/07"
    assert clean_admission_no("") is None
    assert issued_admission_no(2026, 42) == "2026/0042"
    for bad in ["/12", "A" * 21, "12 34", "A#1"]:
        with pytest.raises(ValidationFailed):
            clean_admission_no(bad)


def test_birthday_and_profile_update() -> None:
    today = NOW.date()
    assert check_birthday(None, today=today) is None
    with pytest.raises(ValidationFailed):
        check_birthday(date(2027, 1, 1), today=today)
    with pytest.raises(ValidationFailed):
        check_birthday(date(1899, 12, 31), today=today)
    p = PersonProfile(tenant_id=uuid4(), user_id=uuid4(), updated_at=NOW)
    p.update(
        admission_no="ab-1",
        gender=Gender.FEMALE,
        date_of_birth=date(2014, 5, 1),
        phone="08031234567",
        address="  1   Marina ",
        now=NOW,
    )
    assert (p.admission_no, p.phone, p.address) == ("AB-1", "+2348031234567", "1 Marina")
    with pytest.raises(ValidationFailed):
        p.update(
            admission_no=None,
            gender=None,
            date_of_birth=None,
            phone=None,
            address="x" * 301,
            now=NOW,
        )


def _user(email: EmailAddress | None, roles: set[str]) -> UserAccount:
    return UserAccount.create(
        realm=Realm.SCHOOL,
        tenant_id=uuid4(),
        email=email,
        full_name="Emeka Nwosu",
        password_hash="x",
        roles=frozenset(roles),
        now=NOW,
    )


def test_only_students_go_without_email() -> None:
    student = _user(None, {"student"})
    assert student.email is None
    with pytest.raises(ValidationFailed):
        _user(None, {"parent"})
    with pytest.raises(ValidationFailed):
        _user(None, {"student", "class_teacher"})
    with pytest.raises(ValidationFailed):
        student.change_access(frozenset({"class_teacher"}), frozenset())
    student.change_email(EmailAddress("emeka@school.ng"))
    student.change_access(frozenset({"student", "class_teacher"}), frozenset())
    with pytest.raises(ValidationFailed):
        student.change_email(None)
