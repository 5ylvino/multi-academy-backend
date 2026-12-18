"""Importing students, staff or parents from the school's own spreadsheet.

- ``GET /people/imports/fields?kind=``: what each kind of import takes, which fields are needed.
- ``GET /people/imports/template?kind=&format=xlsx|csv``: an empty sheet with an example row.
- ``POST /people/imports/read`` (multipart: ``kind``, ``file``, optional ``sheet``): the rows as
  text and a suggested field for each column. Nothing is saved.
- ``POST /people/imports/preview``: rows with the mapping applied (field to value); each comes
  back ready, with warnings or with errors. Nothing is saved.
- ``POST /people/imports``: saves the rows in one transaction, or nothing if any row has an
  error (422 ``rows_have_errors``, with the rows). ``import_id`` comes from the browser, so a
  repeated request is refused (409 ``import_already_saved``). Students' one-time passwords are
  in the response once.
- ``GET /people/imports``: recent imports.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, File, Form, Query, Response, UploadFile, status
from pydantic import Field, field_validator

from app.domain.identity.people_import import MAX_CELL, MAX_ROWS, ImportKind, parse_kind
from app.domain.shared.errors import ValidationFailed
from app.presentation.http.dependencies.auth import SchoolPrincipal
from app.presentation.http.dependencies.context import UseCasesDep
from app.presentation.http.v1.schemas import ApiModel
from app.use_cases.identity.people_import import ImportRow

router = APIRouter(prefix="/people/imports", tags=["people"])

MAX_FILE_BYTES = 5 * 1024 * 1024
KindQuery = Annotated[ImportKind, Query(description="students, staff or parents")]
_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class FieldModel(ApiModel):
    key: str
    label: str
    need: Literal["required", "name", "optional"]
    example: str
    hint: str
    #: Parent fields on a student sheet share a group: father, mother or guardian.
    group: str


class SheetRowModel(ApiModel):
    number: int
    cells: list[str]


class SheetModel(ApiModel):
    kind: ImportKind
    file_name: str
    sheet: str
    sheets: list[str]
    header_row: int
    headers: list[str]
    suggested: list[str | None] = Field(
        description="A field key for each column, or null to leave the column out"
    )
    rows: list[SheetRowModel]
    truncated: bool = Field(description=f"The sheet had more than {MAX_ROWS} rows")
    fields: list[FieldModel]


class RowIn(ApiModel):
    number: int = Field(ge=1, le=1_000_000, description="The row's number in the sheet")
    values: dict[str, str] = Field(description="Field key to the cell's text")

    @field_validator("values")
    @classmethod
    def _short(cls, v: dict[str, str]) -> dict[str, str]:
        if len(v) > 40:
            raise ValueError("Too many fields.")
        return {k[:40]: (text or "")[: MAX_CELL * 4] for k, text in v.items()}


class PreviewRequest(ApiModel):
    kind: ImportKind
    rows: list[RowIn] = Field(min_length=1, max_length=MAX_ROWS)
    default_section_ids: list[UUID] = Field(
        default_factory=list,
        max_length=20,
        description="Staff: sections for teachers and heads whose row names none",
    )


class CommitRequest(PreviewRequest):
    import_id: UUID = Field(description="Made by the browser once per import, so a retry is safe")
    file_name: str = Field(default="", max_length=200)


class IssueModel(ApiModel):
    field: str | None
    level: Literal["error", "warning", "info"]
    code: str
    message: str


class ParentModel(ApiModel):
    relationship: str
    name: str
    email: str
    action: Literal["invite", "link", "same"]


class RowCheckModel(ApiModel):
    number: int
    status: Literal["ready", "warning", "error"]
    action: Literal["create", "invite", "link"]
    full_name: str
    email: str | None
    issues: list[IssueModel]
    admission_no: str | None
    class_name: str | None
    roles: list[str]
    sections: list[str]
    parents: list[ParentModel]
    children: list[str]


class PreviewModel(ApiModel):
    kind: ImportKind
    rows: list[RowCheckModel]
    ready: int
    warnings: int
    errors: int
    notices: list[IssueModel]


class CredentialModel(ApiModel):
    number: int
    full_name: str
    admission_no: str
    sign_in_with: str
    temporary_password: str = Field(description="Shown once. Hand it to the student.")
    class_name: str | None


class CommitModel(ApiModel):
    import_id: UUID
    kind: ImportKind
    students_created: int
    staff_invited: int
    parents_invited: int
    links_added: int
    enrolled: int
    credentials: list[CredentialModel]


class HistoryModel(ApiModel):
    id: UUID
    kind: ImportKind
    file_name: str
    created_by: str
    created_at: datetime
    rows: int
    people_created: int
    links_added: int
    enrolled: int


def _rows(body: PreviewRequest) -> list[ImportRow]:
    return [ImportRow(number=r.number, values=r.values) for r in body.rows]


@router.get("/fields", response_model=list[FieldModel])
async def import_fields(
    kind: KindQuery, principal: SchoolPrincipal, uc: UseCasesDep
) -> list[FieldModel]:
    return [FieldModel.model_validate(f) for f in uc.people_import.fields(principal, kind)]


@router.get(
    "/template",
    response_class=Response,
    responses={200: {"content": {_XLSX: {}, "text/csv": {}}}},
)
async def import_template(
    kind: KindQuery,
    principal: SchoolPrincipal,
    uc: UseCasesDep,
    file_format: Annotated[Literal["xlsx", "csv"], Query(alias="format")] = "xlsx",
) -> Response:
    data = await uc.people_import.template(principal, kind, file_format)
    media = _XLSX if file_format == "xlsx" else "text/csv; charset=utf-8"
    return Response(
        content=data,
        media_type=media,
        headers={
            "Content-Disposition": f'attachment; filename="{kind.value}-template.{file_format}"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/read", response_model=SheetModel)
async def read_sheet(
    principal: SchoolPrincipal,
    uc: UseCasesDep,
    kind: Annotated[str, Form(max_length=16)],
    file: Annotated[UploadFile, File(description="An .xlsx or CSV file, up to 5 MB")],
    sheet: Annotated[str | None, Form(max_length=100)] = None,
) -> SheetModel:
    data = await file.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise ValidationFailed(
            "Upload a file of up to 5 MB. Split a larger list into several files.",
            code="file_too_large",
            details={"field": "file"},
        )
    if not data:
        raise ValidationFailed("The file is empty.", details={"field": "file"})
    view = await uc.people_import.read(
        principal,
        parse_kind(kind),
        data=data,
        file_name=(file.filename or "upload")[:200],
        sheet=sheet or None,
    )
    return SheetModel.model_validate(view)


@router.post("/preview", response_model=PreviewModel)
async def preview_import(
    body: PreviewRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> PreviewModel:
    view = await uc.people_import.preview(
        principal, body.kind, _rows(body), default_section_ids=body.default_section_ids
    )
    return PreviewModel.model_validate(view)


@router.post("", response_model=CommitModel, status_code=status.HTTP_201_CREATED)
async def commit_import(
    body: CommitRequest, principal: SchoolPrincipal, uc: UseCasesDep, response: Response
) -> CommitModel:
    view = await uc.people_import.commit(
        principal,
        body.kind,
        _rows(body),
        import_id=body.import_id,
        file_name=body.file_name,
        default_section_ids=body.default_section_ids,
    )
    response.headers["Cache-Control"] = "no-store"
    return CommitModel.model_validate(view)


@router.get("", response_model=list[HistoryModel])
async def import_history(
    principal: SchoolPrincipal,
    uc: UseCasesDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> list[HistoryModel]:
    return [
        HistoryModel.model_validate(v)
        for v in await uc.people_import.history(principal, limit=limit)
    ]
