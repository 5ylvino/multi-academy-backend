"""People's school records, and adding students who have no email address.

- ``GET /people/{id}``: the record (yourself, your child, or people you manage).
- ``PATCH /people/{id}``: change only the fields sent; send ``null`` to clear one. People may
  change their own phone and address.
- ``POST /people/students``: add a student, with or without an email. The response holds a
  one-time password to hand to the student; it is never shown again.
- ``POST /people/students/{id}/password-reset``: a new one-time password for a student.
- ``GET`` / ``PATCH /people/admission-settings``: the pattern issued admission numbers follow
  (prefix, year, separator, digits, yearly restart) and where the sequence continues.
"""

from __future__ import annotations

from datetime import date
from uuid import UUID

from fastapi import APIRouter
from pydantic import EmailStr, Field

from app.domain.identity.admission import YearStyle
from app.domain.identity.profile import Gender
from app.presentation.http.dependencies.auth import SchoolPrincipal
from app.presentation.http.dependencies.context import UseCasesDep
from app.presentation.http.v1.schemas import ApiModel
from app.use_cases.identity.people import ProfileChanges

router = APIRouter(prefix="/people", tags=["people"])


class AdmissionSettingsModel(ApiModel):
    prefix: str
    year: YearStyle
    separator: str
    digits: int
    restart_yearly: bool
    next_number: str


class AdmissionSettingsRequest(ApiModel):
    """Only the fields sent change."""

    prefix: str | None = Field(default=None, max_length=8)
    year: YearStyle | None = None
    separator: str | None = Field(default=None, max_length=1)
    digits: int | None = Field(default=None, ge=3, le=6)
    restart_yearly: bool | None = None
    #: Where the current sequence continues, e.g. 501 for a school already at 500.
    next_sequence: int | None = Field(default=None, ge=1, le=999_999)


# Declared before ``/{user_id}`` so the path isn't read as an id.
@router.get("/admission-settings", response_model=AdmissionSettingsModel)
async def admission_settings(principal: SchoolPrincipal, uc: UseCasesDep) -> AdmissionSettingsModel:
    return AdmissionSettingsModel.model_validate(await uc.admission_numbers.settings(principal))


@router.patch("/admission-settings", response_model=AdmissionSettingsModel)
async def update_admission_settings(
    body: AdmissionSettingsRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> AdmissionSettingsModel:
    view = await uc.admission_numbers.update(
        principal,
        prefix=body.prefix,
        year=body.year,
        separator=body.separator,
        digits=body.digits,
        restart_yearly=body.restart_yearly,
        next_sequence=body.next_sequence,
    )
    return AdmissionSettingsModel.model_validate(view)


class PersonModel(ApiModel):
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


class PersonPatch(ApiModel):
    full_name: str | None = Field(default=None, min_length=1, max_length=160)
    email: EmailStr | None = None
    admission_no: str | None = Field(default=None, max_length=20)
    gender: Gender | None = None
    date_of_birth: date | None = None
    phone: str | None = Field(default=None, max_length=24)
    address: str | None = Field(default=None, max_length=300)


class NewStudent(ApiModel):
    full_name: str = Field(min_length=1, max_length=160)
    email: EmailStr | None = None
    admission_no: str | None = Field(
        default=None, max_length=20, description="Leave out to issue the next one (2026/0042)"
    )
    gender: Gender | None = None
    date_of_birth: date | None = None
    phone: str | None = Field(default=None, max_length=24)


class CredentialsModel(ApiModel):
    student: PersonModel
    sign_in_with: str
    temporary_password: str = Field(description="Shown once. Hand it to the student.")


@router.get("/{user_id}", response_model=PersonModel)
async def get_person(user_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep) -> PersonModel:
    return PersonModel.model_validate(await uc.people.profile(principal, user_id))


@router.patch("/{user_id}", response_model=PersonModel)
async def patch_person(
    user_id: UUID, body: PersonPatch, principal: SchoolPrincipal, uc: UseCasesDep
) -> PersonModel:
    sent = body.model_fields_set
    changes = ProfileChanges(
        full_name=body.full_name,
        **{
            name: (
                str(getattr(body, name)) if name == "email" and body.email else getattr(body, name)
            )
            for name in ("email", "admission_no", "gender", "date_of_birth", "phone", "address")
            if name in sent
        },
    )
    return PersonModel.model_validate(await uc.people.update(principal, user_id, changes))


@router.post("/students", response_model=CredentialsModel, status_code=201)
async def add_student(
    body: NewStudent, principal: SchoolPrincipal, uc: UseCasesDep
) -> CredentialsModel:
    created = await uc.people.add_student(
        principal,
        full_name=body.full_name,
        email=str(body.email) if body.email else None,
        admission_no=body.admission_no,
        gender=body.gender,
        date_of_birth=body.date_of_birth,
        phone=body.phone,
    )
    return CredentialsModel.model_validate(created)


@router.post("/students/{user_id}/password-reset", response_model=CredentialsModel)
async def reset_student_password(
    user_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep
) -> CredentialsModel:
    return CredentialsModel.model_validate(
        await uc.people.reset_student_password(principal, user_id)
    )
