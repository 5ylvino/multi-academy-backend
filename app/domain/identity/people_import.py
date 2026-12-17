"""Bringing many students, staff or parents in from a school's own spreadsheet.

Every school keeps its lists differently: other column names, other orders, more or fewer
details, names in one column or three, dates typed every way. This module holds the pure rules:

- ``FIELDS``: what each kind of import can take, which fields are truly needed, and the words a
  header may use for each (``suggest_mapping`` matches headers to fields, then looks at sample
  values for columns whose header says nothing useful).
- Readers for one cell each (names, gender, dates, phones, relationships, roles, children), which
  accept the many ways people write them and say plainly what they couldn't read.

What is truly needed: a name for everyone, and an email for staff and parents (their invitation
goes there). Everything else may be blank. A value given but unreadable is a warning and left
out, except where leaving it out would quietly do the wrong thing (an admission number, a
class, a role, a child), which is an error the school fixes in the preview.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum
from uuid import UUID

from app.domain.identity.guardians import Relationship
from app.domain.identity.profile import Gender, clean_admission_no, normalise_phone
from app.domain.identity.roles import SchoolRole
from app.domain.shared.errors import ValidationFailed
from app.domain.shared.value_objects import EmailAddress

#: Most rows one import takes. Larger lists are split into several files.
MAX_ROWS = 2000
#: Most columns read from a sheet.
MAX_COLUMNS = 60
#: Longest cell kept, in characters.
MAX_CELL = 300


class ImportKind(StrEnum):
    STUDENTS = "students"
    STAFF = "staff"
    PARENTS = "parents"


class Need(StrEnum):
    """How much a field is needed."""

    REQUIRED = "required"
    #: One of the name fields: a full name, or a first and last name.
    NAME = "name"
    OPTIONAL = "optional"


@dataclass(frozen=True, slots=True)
class ImportField:
    key: str
    label: str
    need: Need
    #: Whole headers (normalised) that mean this field.
    phrases: tuple[str, ...]
    #: Word groups a header must touch, one word from each group. More groups, stronger match.
    groups: tuple[frozenset[str], ...]
    example: str
    hint: str = ""
    #: Fields that describe a parent on a student row share a group name.
    group: str = ""


def _w(*words: str) -> frozenset[str]:
    return frozenset(words)


_NAME = _w("name", "names", "fullname")
_FIRST = _w("first", "given", "forename", "forenames", "christian", "other", "others", "firstname")
_MIDDLE = _w("middle", "middlename")
_LAST = _w("last", "surname", "family", "lastname")
_EMAIL = _w("email", "mail", "emails")
_PHONE = _w("phone", "mobile", "tel", "telephone", "gsm", "cell", "whatsapp", "phones", "contact")
_ADDRESS = _w("address", "residence", "residential")
_FATHER = _w("father", "fathers", "dad", "daddy")
_MOTHER = _w("mother", "mothers", "mum", "mom", "mummy", "mommy")
_GUARDIAN = _w("guardian", "guardians", "parent", "parents", "sponsor")
_RELATION = _w("relationship", "relation", "relationships")
_PARENT_WORDS = _FATHER | _MOTHER | _GUARDIAN

#: Headers about things we don't keep: never matched to a field, even if they mention one.
_IGNORED = _w(
    "occupation", "job", "work", "office", "religion", "state", "origin", "nationality",
    "lga", "tribe", "income", "employer", "business", "blood", "genotype", "allergy",
    "remark", "remarks", "comment", "comments", "note", "notes", "s/n", "sn", "serial",
    "photo", "picture", "signature", "fee", "fees", "amount", "balance", "paid",
)  # fmt: skip


def _names(group: str = "") -> list[ImportField]:
    return [
        ImportField(
            "full_name",
            "Full name",
            Need.NAME,
            ("name", "names", "full name", "fullname", "full names", "student name", "pupil name",
             "learner name", "staff name", "teacher name", "parent name", "name of student",
             "name of pupil", "student", "pupil", "learner", "student names", "pupils name",
             "students name", "name of staff", "name of parent", "parent guardian name"),
            (_NAME,),
            "Ada Chioma Obi",
            "Or use first, middle and last name columns.",
        ),
        ImportField(
            "first_name",
            "First name",
            Need.NAME,
            ("first name", "firstname", "given name", "given names", "forename", "forenames",
             "other names", "other name", "othernames", "christian name"),
            (_FIRST, _NAME | _FIRST),
            "Ada",
        ),
        ImportField(
            "middle_name",
            "Middle name",
            Need.OPTIONAL,
            ("middle name", "middle names", "middlename"),
            (_MIDDLE,),
            "Chioma",
        ),
        ImportField(
            "last_name",
            "Last name",
            Need.NAME,
            ("last name", "lastname", "surname", "family name", "surnames"),
            (_LAST,),
            "Obi",
        ),
    ]  # fmt: skip


def _contact(*, email_need: Need) -> list[ImportField]:
    return [
        ImportField(
            "email",
            "Email",
            email_need,
            ("email", "email address", "e mail", "mail", "emails"),
            (_EMAIL,),
            "ada.obi@example.com",
        ),
        ImportField(
            "phone",
            "Phone",
            Need.OPTIONAL,
            ("phone", "phone number", "mobile", "telephone", "gsm", "phone no"),
            (_PHONE,),
            "0803 123 4567",
        ),
    ]


_GENDER = ImportField(
    "gender",
    "Gender",
    Need.OPTIONAL,
    ("gender", "sex", "m f"),
    (_w("gender", "sex"),),
    "Female",
    "Female or male (F and M work too).",
)
_BIRTH = ImportField(
    "date_of_birth",
    "Date of birth",
    Need.OPTIONAL,
    ("dob", "d o b", "date of birth", "birth date", "birthday", "birthdate", "born"),
    (_w("birth", "dob", "birthday", "birthdate", "born"),),
    "2014-03-21",
    "Day first, as in 21/03/2014, or 2014-03-21.",
)
_ADDRESS_FIELD = ImportField(
    "address",
    "Home address",
    Need.OPTIONAL,
    ("address", "home address", "residential address", "contact address"),
    (_ADDRESS,),
    "12 Allen Avenue, Ikeja",
)


def _parent(prefix: str, label: str, words: frozenset[str], example: str) -> list[ImportField]:
    first = example.split()[1].lower()
    return [
        ImportField(
            f"{prefix}_name",
            f"{label}'s name",
            Need.OPTIONAL,
            (prefix, f"{prefix} name", f"{prefix}s name", f"name of {prefix}"),
            (words,),
            example,
            group=prefix,
        ),
        ImportField(
            f"{prefix}_email",
            f"{label}'s email",
            Need.OPTIONAL,
            (f"{prefix} email", f"{prefix}s email"),
            (words, _EMAIL),
            f"{first}.obi@example.com",
            "Needed to invite them.",
            group=prefix,
        ),
        ImportField(
            f"{prefix}_phone",
            f"{label}'s phone",
            Need.OPTIONAL,
            (f"{prefix} phone", f"{prefix}s phone", f"{prefix} phone number"),
            (words, _PHONE),
            "0805 765 4321",
            group=prefix,
        ),
    ]


_RELATIONSHIP_HINT = "Mother, father, guardian, sponsor or other. Guardian if blank."

_STUDENT_FIELDS: tuple[ImportField, ...] = (
    *_names(),
    ImportField(
        "admission_no",
        "Admission number",
        Need.OPTIONAL,
        (
            "admission no",
            "admission number",
            "adm no",
            "admno",
            "admission",
            "reg no",
            "registration number",
            "student id",
            "matric no",
            "admission num",
            "reg number",
        ),
        (_w("admission", "adm", "admno", "reg", "registration", "matric", "regno"),),
        "2026/0042",
        "Leave blank to issue the next number.",
    ),
    *_contact(email_need=Need.OPTIONAL),
    _GENDER,
    _BIRTH,
    _ADDRESS_FIELD,
    ImportField(
        "class",
        "Class",
        Need.OPTIONAL,
        ("class", "class name", "current class", "class arm", "form", "grade", "stream"),
        (_w("class", "form", "grade", "stream", "arm"),),
        "JSS 1A",
        "The class name or code as the school has it.",
    ),
    *_parent("father", "Father", _FATHER, "Mr Emeka Obi"),
    *_parent("mother", "Mother", _MOTHER, "Mrs Ngozi Obi"),
    *_parent("guardian", "Guardian", _GUARDIAN, "Mrs Bisi Adeyemi"),
    ImportField(
        "guardian_relationship",
        "Guardian's relationship",
        Need.OPTIONAL,
        ("guardian relationship", "relationship", "relationship to student", "relation"),
        (_RELATION,),
        "Aunt",
        _RELATIONSHIP_HINT,
        group="guardian",
    ),
)

_STAFF_FIELDS: tuple[ImportField, ...] = (
    *_names(),
    *_contact(email_need=Need.REQUIRED),
    ImportField(
        "role",
        "Role",
        Need.OPTIONAL,
        ("role", "roles", "position", "designation", "job title", "post", "duty", "rank"),
        (_w("role", "roles", "position", "designation", "post", "duty", "rank"),),
        "Subject teacher",
        "Subject teacher if blank. Several roles can be separated by commas.",
    ),
    ImportField(
        "section",
        "Section",
        Need.OPTIONAL,
        ("section", "sections", "school section", "division", "department"),
        (_w("section", "sections", "division", "department"),),
        "Secondary",
        "Needed for teachers and heads when the school has more than one section.",
    ),
    _GENDER,
    _BIRTH,
    _ADDRESS_FIELD,
)

_PARENT_FIELDS: tuple[ImportField, ...] = (
    *_names(),
    *_contact(email_need=Need.REQUIRED),
    ImportField(
        "children",
        "Children",
        Need.OPTIONAL,
        (
            "children",
            "child",
            "wards",
            "ward",
            "students",
            "student",
            "pupils",
            "child name",
            "children names",
            "admission no",
            "admission number",
            "child admission no",
            "childrens admission numbers",
        ),
        (
            _w(
                "child",
                "children",
                "childrens",
                "ward",
                "wards",
                "student",
                "students",
                "pupil",
                "pupils",
                "kids",
                "admission",
                "adm",
            ),
        ),
        "2026/0042, 2026/0043",
        "Admission numbers (or exact names) of their children, separated by commas.",
    ),
    ImportField(
        "relationship",
        "Relationship",
        Need.OPTIONAL,
        ("relationship", "relation", "relationship to child", "relationship to student"),
        (_RELATION,),
        "Mother",
        _RELATIONSHIP_HINT,
    ),
    _GENDER,
    _ADDRESS_FIELD,
)

FIELDS: dict[ImportKind, tuple[ImportField, ...]] = {
    ImportKind.STUDENTS: _STUDENT_FIELDS,
    ImportKind.STAFF: _STAFF_FIELDS,
    ImportKind.PARENTS: _PARENT_FIELDS,
}

#: The parents a student row may describe, and the relationship each one is.
PARENT_GROUPS: tuple[tuple[str, Relationship | None], ...] = (
    ("father", Relationship.FATHER),
    ("mother", Relationship.MOTHER),
    ("guardian", None),  # from the relationship column, guardian if blank
)


def field_keys(kind: ImportKind) -> frozenset[str]:
    return frozenset(f.key for f in FIELDS[kind])


def parse_kind(value: str) -> ImportKind:
    try:
        return ImportKind(value)
    except ValueError as exc:
        raise ValidationFailed(
            "Choose students, staff or parents.", details={"field": "kind"}
        ) from exc


# ---- matching columns to fields ----------------------------------------------------------------

_SPLIT = re.compile(r"[^a-z0-9]+")


def normalise_header(text: str) -> str:
    """``"Father's E-mail"`` becomes ``"father s e mail"``; ``"S/N"`` becomes ``"s n"``."""
    return " ".join(_SPLIT.split(text.lower())).strip()


def _tokens(header: str) -> set[str]:
    words = set(header.split())
    # "e mail" and "d o b" are one word each
    joined = header.replace(" ", "")
    if "email" in joined:
        words.add("email")
    if joined in {"dob", "fullname", "firstname", "lastname", "othernames", "admno"}:
        words.add(joined)
    if any(w.endswith("s") and w[:-1] in {"father", "mother", "parent", "guardian"} for w in words):
        words |= {w[:-1] for w in words if w.endswith("s")}
    return words


def _score(field: ImportField, header: str, words: set[str]) -> int:
    if header in field.phrases:
        return 1000
    if not field.groups or not all(words & g for g in field.groups):
        return 0
    return 100 * len(field.groups) + len(words & frozenset().union(*field.groups))


_EMAIL_VALUE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_PHONE_VALUE = re.compile(r"^\+?[\d\s\-()]{7,18}$")
_GENDER_VALUES = frozenset({"m", "f", "male", "female", "boy", "girl"})


def _sniff(values: Sequence[str]) -> str | None:
    """What a column's values look like, for headers that say nothing."""
    seen = [v.strip() for v in values if v and v.strip()]
    if len(seen) < 2:
        return None

    def share(test: Callable[[str], bool]) -> float:
        return sum(1 for v in seen if test(v)) / len(seen)

    if share(lambda v: _EMAIL_VALUE.match(v) is not None) >= 0.6:
        return "email"
    if share(lambda v: v.lower() in _GENDER_VALUES) >= 0.8:
        return "gender"
    if share(lambda v: _safe_date(v) is not None) >= 0.6:
        return "date_of_birth"
    if (
        share(lambda v: _PHONE_VALUE.match(v) is not None and len(re.sub(r"\D", "", v)) >= 10)
        >= 0.6
    ):
        return "phone"
    return None


def suggest_mapping(
    kind: ImportKind, headers: Sequence[str], samples: Sequence[Sequence[str]]
) -> list[str | None]:
    """A field for each column, or ``None`` to skip it. Each field is used once at most.

    ``samples`` holds a few values per column, in the same order as ``headers``.
    """
    fields = FIELDS[kind]
    normalised = [normalise_header(h) for h in headers]
    candidates: list[tuple[int, int, str]] = []
    for col, header in enumerate(normalised):
        words = _tokens(header)
        if words & _IGNORED:
            continue
        # On a student sheet, a header naming a parent is about that parent ("Father's other
        # names" is not the student's first name).
        about_parent = kind is ImportKind.STUDENTS and bool(words & _PARENT_WORDS)
        for f in fields:
            if about_parent and not f.group:
                continue
            score = _score(f, header, words)
            if score:
                candidates.append((score, -col, f.key))
    chosen: list[str | None] = [None] * len(headers)
    used: set[str] = set()
    for _, neg_col, key in sorted(candidates, reverse=True):
        col = -neg_col
        if chosen[col] is None and key not in used:
            chosen[col] = key
            used.add(key)
    # A lone "Name" column next to first and last name columns is a full name only if those
    # weren't found; leave it as is. Columns still unmatched may tell by their values.
    keys = field_keys(kind)
    for col, header in enumerate(normalised):
        if chosen[col] is not None or _tokens(header) & _IGNORED:
            continue
        guess = _sniff(samples[col] if col < len(samples) else [])
        if guess and guess in keys and guess not in used:
            chosen[col] = guess
            used.add(guess)
    return chosen


# ---- reading cells ------------------------------------------------------------------------------


def clean(value: str | None) -> str:
    """Trim, collapse inner spaces and cap the length."""
    if value is None:
        return ""
    return " ".join(str(value).split())[:MAX_CELL]


_PARTICLES = frozenset({"de", "da", "van", "von", "del", "la", "le", "bin", "binti"})


def _title_word(word: str) -> str:
    def cap(part: str) -> str:
        return part[:1].upper() + part[1:].lower() if part else part

    word = "-".join(cap(p) for p in word.split("-"))
    word = "'".join(cap(p) if i == 0 or len(p) > 1 else p for i, p in enumerate(word.split("'")))
    if word.startswith("Mc") and len(word) > 2:
        word = "Mc" + word[2].upper() + word[3:]
    return word


def tidy_name(text: str) -> str:
    """Spaces collapsed; each word typed all in capitals or all in lower case is put in title
    case ("ADA chioma OBI" becomes "Ada Chioma Obi"); a word in mixed case ("McDonald") is kept
    as typed."""
    text = clean(text).strip(" ,.")
    out = []
    for i, word in enumerate(text.split(" ") if text else []):
        letters = [c for c in word if c.isalpha()]
        if letters and not (all(c.isupper() for c in letters) or all(c.islower() for c in letters)):
            out.append(word)
        elif i and word.lower() in _PARTICLES:
            out.append(word.lower())
        else:
            out.append(_title_word(word))
    return " ".join(out)


def compose_name(full: str, first: str, middle: str, last: str) -> str:
    """The person's name from whichever columns the sheet had. "OBI, Ada" (surname first with a
    comma) in a full-name column becomes "Ada Obi"."""
    full = clean(full)
    if full:
        if full.count(",") == 1:
            surname, rest = (tidy_name(p) for p in full.split(","))
            if surname and rest:
                return f"{rest} {surname}"
        return tidy_name(full)
    return tidy_name(" ".join(p for p in (clean(first), clean(middle), clean(last)) if p))


_MALE = frozenset({"m", "male", "boy", "man", "mr", "masculine"})
_FEMALE = frozenset({"f", "female", "girl", "woman", "mrs", "miss", "ms", "feminine"})


def read_gender(value: str) -> Gender | None:
    text = clean(value).lower().strip(".")
    if not text:
        return None
    if text in _MALE:
        return Gender.MALE
    if text in _FEMALE:
        return Gender.FEMALE
    raise ValidationFailed(f"“{clean(value)}” isn't female or male.", code="gender_unreadable")


_MONTHS = {
    m: i
    for i, names in enumerate(
        (
            ("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"),
            ("may",), ("jun", "june"), ("jul", "july"), ("aug", "august"),
            ("sep", "sept", "september"), ("oct", "october"), ("nov", "november"),
            ("dec", "december"),
        ),
        start=1,
    )
    for m in names
}  # fmt: skip
_NUMERIC_DATE = re.compile(r"^(\d{1,4})[/\-.](\d{1,2})[/\-.](\d{1,4})$")
_WORDY_DATE = re.compile(r"^(\d{1,2})(?:st|nd|rd|th)?[\s\-/,.]+([a-z]+)[\s\-/,.]+(\d{2,4})$")
_WORDY_US = re.compile(r"^([a-z]+)[\s\-/.]+(\d{1,2})(?:st|nd|rd|th)?[\s,\-/.]+(\d{2,4})$")
_EXCEL_EPOCH = date(1899, 12, 30)


def _year(text: str, today: date) -> int:
    """Two-digit years count back from this year: "14" is 2014, "85" is 1985."""
    y = int(text)
    if len(text) == 2:
        y += 2000 if y <= today.year % 100 else 1900
    return y


def _safe_date(text: str) -> date | None:
    try:
        return read_date(text, today=date(2099, 12, 31))
    except ValidationFailed:
        return None


def read_date(value: str, *, today: date) -> date | None:
    """Dates as schools type them. Day first when it is unclear (03/04/2014 is 3 April), as in
    Nigeria; month first only when the day can't be first (04/23/2014). A whole number between
    1000 and 80000 is an Excel date serial."""
    text = clean(value).lower()
    if not text:
        return None
    try:
        if text.isdigit() and 1000 <= int(text) <= 80000:
            return _EXCEL_EPOCH + timedelta(days=int(text))
        if m := _NUMERIC_DATE.match(text):
            a, b, c = m.groups()
            if len(a) == 4:  # 2014-03-21 or 2014/03/21
                return date(int(a), int(b), int(c))
            day, month, year = int(a), int(b), _year(c, today)
            if month > 12 >= day:
                day, month = month, day
            return date(year, month, day)
        if m := _WORDY_DATE.match(text):
            day_s, month_s, year_s = m.groups()
            return date(_year(year_s, today), _MONTHS[month_s], int(day_s))
        if m := _WORDY_US.match(text):
            month_s, day_s, year_s = m.groups()
            return date(_year(year_s, today), _MONTHS[month_s], int(day_s))
        if len(text) >= 10 and text[4] == "-" and text[7] == "-":  # 2014-03-21T00:00:00
            return date.fromisoformat(text[:10])
    except (ValueError, KeyError):
        pass
    raise ValidationFailed(f"“{clean(value)}” isn't a date we can read.", code="date_unreadable")


def read_phone(value: str) -> str | None:
    """A phone in international form. Spreadsheets drop the leading 0 of numbers kept as
    numbers (8031234567), so a 10-digit Nigerian mobile gets it back."""
    text = clean(value)
    if not text:
        return None
    digits = re.sub(r"[\s\-().]", "", text)
    if digits.isdigit() and len(digits) == 10 and digits[0] in "789":
        digits = "0" + digits
    try:
        return normalise_phone(digits)
    except ValidationFailed as exc:
        raise ValidationFailed(
            f"“{text}” isn't a phone number we can read.", code="phone_unreadable"
        ) from exc


def read_email(value: str) -> EmailAddress | None:
    text = clean(value).strip("<>").removeprefix("mailto:")
    if not text:
        return None
    try:
        return EmailAddress(text)
    except ValidationFailed as exc:
        raise ValidationFailed(
            f"“{clean(value)}” isn't an email address.", code="email_unreadable"
        ) from exc


def read_admission_no(value: str) -> str | None:
    try:
        return clean_admission_no(clean(value))
    except ValidationFailed as exc:
        raise ValidationFailed(
            f"“{clean(value)}”: admission numbers use letters, digits, / and -, "
            "up to 20 characters.",
            code="admission_no_unreadable",
        ) from exc


_RELATIONSHIPS: dict[str, Relationship] = {
    **dict.fromkeys(("mother", "mum", "mom", "mummy", "mommy", "mama", "ma", "mrs"),
                    Relationship.MOTHER),
    **dict.fromkeys(("father", "dad", "daddy", "papa", "pa", "mr"), Relationship.FATHER),
    **dict.fromkeys(("guardian", "parent", "legal guardian", "parent guardian"),
                    Relationship.GUARDIAN),
    **dict.fromkeys(("sponsor", "benefactor", "payer"), Relationship.SPONSOR),
    **dict.fromkeys(("other", "aunt", "aunty", "auntie", "uncle", "grandmother", "grandfather",
                     "grandma", "grandpa", "grandparent", "brother", "sister", "sibling",
                     "cousin", "stepmother", "stepfather", "relative", "family friend"),
                    Relationship.OTHER),
}  # fmt: skip


def read_relationship(value: str) -> Relationship:
    """Guardian when blank."""
    text = normalise_header(clean(value))
    if not text:
        return Relationship.GUARDIAN
    if text in _RELATIONSHIPS:
        return _RELATIONSHIPS[text]
    raise ValidationFailed(
        f"“{clean(value)}” isn't a relationship we know. Use mother, father, guardian, "
        "sponsor or other.",
        code="relationship_unreadable",
    )


_ROLE_WORDS: dict[str, SchoolRole] = {
    **{normalise_header(r.value): r for r in SchoolRole},
    **dict.fromkeys(("teacher", "teachers", "subject teacher", "tutor", "instructor",
                     "teaching staff", "class tutor"), SchoolRole.SUBJECT_TEACHER),
    **dict.fromkeys(("class teacher", "form teacher", "form master", "form mistress",
                     "class master", "class mistress"), SchoolRole.CLASS_TEACHER),
    **dict.fromkeys(("principal",), SchoolRole.PRINCIPAL),
    **dict.fromkeys(("vice principal", "vp", "vice principal academics",
                     "vice principal admin"), SchoolRole.VICE_PRINCIPAL),
    **dict.fromkeys(("head teacher", "headteacher", "headmaster", "headmistress", "head"),
                    SchoolRole.HEAD_TEACHER),
    **dict.fromkeys(("assistant head teacher", "assistant head", "deputy head",
                     "deputy head teacher"), SchoolRole.ASSISTANT_HEAD_TEACHER),
    **dict.fromkeys(("bursar", "accountant", "accounts", "finance officer", "cashier"),
                    SchoolRole.BURSAR),
    **dict.fromkeys(("admin", "administrative staff", "administrator", "secretary", "clerk",
                     "receptionist", "admin officer", "non teaching staff", "registrar"),
                    SchoolRole.ADMINISTRATIVE_STAFF),
    **dict.fromkeys(("school admin", "school administrator"), SchoolRole.SCHOOL_ADMIN),
    **dict.fromkeys(("it admin", "ict admin", "it", "ict"), SchoolRole.IT_ADMIN),
    **dict.fromkeys(("director", "proprietor", "proprietress", "owner"), SchoolRole.DIRECTOR),
    **dict.fromkeys(("driver", "bus driver"), SchoolRole.DRIVER),
    **dict.fromkeys(("guard", "security", "gateman", "security guard", "gate man"),
                    SchoolRole.GUARD),
    **dict.fromkeys(("nurse", "school nurse", "matron", "health officer"), SchoolRole.NURSE),
}  # fmt: skip
_LIST_SPLIT = re.compile(r"\s*(?:[,;|\n]|\band\b|&)\s*")
STAFF_DEFAULT_ROLE = SchoolRole.SUBJECT_TEACHER


def read_roles(value: str) -> frozenset[SchoolRole]:
    """Staff roles; the default (subject teacher) when blank. Students and parents are not
    staff roles."""
    parts = [normalise_header(p) for p in _LIST_SPLIT.split(clean(value).lower())]
    parts = [p for p in parts if p]
    if not parts:
        return frozenset({STAFF_DEFAULT_ROLE})
    roles: set[SchoolRole] = set()
    for part in parts:
        role = _ROLE_WORDS.get(part)
        if role is None or role in {SchoolRole.STUDENT, SchoolRole.PARENT}:
            raise ValidationFailed(
                f"“{part}” isn't a staff role here. Use, for example, subject teacher, class "
                "teacher, principal, bursar or administrative staff.",
                code="role_unreadable",
            )
        roles.add(role)
    return frozenset(roles)


def split_list(value: str) -> list[str]:
    """Several values in one cell, separated by commas, semicolons, bars or new lines. Not
    by "/", which admission numbers use."""
    text = str(value or "").replace("\r", "\n")
    out: list[str] = []
    for part in re.split(r"[,;|\n]", text):
        item = clean(part)
        if item and item not in out:
            out.append(item)
    return out


def match_key(text: str) -> str:
    """How class and section names are compared: case, spaces and punctuation ignored, so
    "JSS 1A", "jss1a" and "JSS-1 A" are the same."""
    return re.sub(r"[^a-z0-9]", "", clean(text).lower())


def name_key(text: str) -> str:
    """How people's names are compared for possible duplicates."""
    return " ".join(sorted(normalise_header(text).split()))


def headers_for(kind: ImportKind) -> list[ImportField]:
    """The fields in template order."""
    return list(FIELDS[kind])


def unique_headers(headers: Iterable[str]) -> list[str]:
    """Blank headers get the column letter; repeated ones get a number."""
    out: list[str] = []
    seen: dict[str, int] = {}
    for i, raw in enumerate(headers):
        text = clean(raw) or f"Column {column_letter(i)}"
        key = text.lower()
        if key in seen:
            seen[key] += 1
            text = f"{text} ({seen[key]})"
        else:
            seen[key] = 1
        out.append(text)
    return out


def column_letter(index: int) -> str:
    letters = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


@dataclass(frozen=True, slots=True)
class PeopleImportRecord:
    """One saved import: who brought in what, and how much. Its id comes from the school's
    browser before saving, so pressing Save twice saves once."""

    tenant_id: UUID
    id: UUID
    kind: ImportKind
    created_by: UUID
    created_at: datetime
    file_name: str
    rows: int
    people_created: int
    links_added: int
    enrolled: int
