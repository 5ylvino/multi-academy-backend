"""School user management: invite staff or students, list accounts, accept an invite."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, status

from app.presentation.http.dependencies.auth import SchoolPrincipal
from app.presentation.http.dependencies.context import ClientInfoDep, UseCasesDep
from app.presentation.http.v1.identity.mfa_schemas import (
    MfaChallengeResponse,
    session_or_challenge,
)
from app.presentation.http.v1.identity.schemas import SessionResponse
from app.presentation.http.v1.identity.users_schemas import (
    AcceptInviteRequest,
    DeactivateUserRequest,
    InvitePreviewRequest,
    InvitePreviewResponse,
    InviteUserRequest,
    SchoolUserLookupList,
    SchoolUserLookupResponse,
    SchoolUserPage,
    SchoolUserResponse,
    UpdateUserRequest,
)
from app.presentation.http.v1.schemas import PageMeta
from app.use_cases.identity.manage_school_users import (
    AcceptInviteCommand,
    InviteSchoolUserCommand,
)
from app.use_cases.identity.user_lifecycle import UpdateSchoolUserCommand

router = APIRouter(tags=["school users"])


@router.post("/users", response_model=SchoolUserResponse, status_code=status.HTTP_201_CREATED)
async def invite_user(
    body: InviteUserRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> SchoolUserResponse:
    view = await uc.invite_school_user(
        principal,
        InviteSchoolUserCommand(
            email=body.email,
            full_name=body.full_name,
            roles=body.roles,
            capabilities=body.capabilities,
            section_ids=body.section_ids,
        ),
    )
    return SchoolUserResponse.model_validate(view)


@router.get("/users/lookup", response_model=SchoolUserLookupList)
async def look_up_users(
    principal: SchoolPrincipal,
    uc: UseCasesDep,
    kind: Annotated[str, Query(max_length=16, description="student, parent, staff or contact")],
    q: Annotated[str, Query(min_length=2, max_length=100)],
    role: Annotated[str | None, Query(max_length=40)] = None,
    active: Annotated[
        bool, Query(description="Only people who have accepted their invite")
    ] = False,
    limit: Annotated[int | None, Query(ge=1, le=20)] = None,
) -> SchoolUserLookupList:
    """Name or admission-number search for person pickers. Students need ``students:read``,
    parents ``correspondence:manage`` or ``students:update``, staff only that you are staff;
    ``users:read`` finds anyone. No contact details are returned."""
    found = await uc.look_up_school_users(
        principal, kind=kind, search=q, role=role, active_only=active, limit=limit
    )
    return SchoolUserLookupList(items=[SchoolUserLookupResponse.model_validate(u) for u in found])


@router.get("/users", response_model=SchoolUserPage)
async def list_users(
    principal: SchoolPrincipal,
    uc: UseCasesDep,
    role: Annotated[str | None, Query(max_length=40)] = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
    cursor: Annotated[str | None, Query(max_length=64)] = None,
    limit: Annotated[int | None, Query(ge=1, le=200)] = None,
) -> SchoolUserPage:
    page = await uc.list_school_users(principal, role=role, search=q, cursor=cursor, limit=limit)
    return SchoolUserPage(
        items=[SchoolUserResponse.model_validate(u) for u in page.items],
        page=PageMeta(next_cursor=page.next_cursor),
    )


@router.post(
    "/schools/{slug}/invites/accept", response_model=MfaChallengeResponse | SessionResponse
)
async def accept_invite(
    slug: str, body: AcceptInviteRequest, uc: UseCasesDep, client: ClientInfoDep
) -> MfaChallengeResponse | SessionResponse:
    """Signs the person in, or returns an "enrol" challenge for roles that need two-step
    verification."""
    issued = await uc.accept_invite(
        AcceptInviteCommand(
            school_slug=slug, token=body.token, password=body.password, client=client
        )
    )
    return session_or_challenge(issued)


@router.post("/schools/{slug}/invites/preview", response_model=InvitePreviewResponse)
async def preview_invite(
    slug: str, body: InvitePreviewRequest, uc: UseCasesDep, client: ClientInfoDep
) -> InvitePreviewResponse:
    """Who the invitation is for and from which school, so the page can greet them. The token
    goes in the body, never the address, so it stays out of logs."""
    found = await uc.preview_invite(slug, body.token, client.ip_address)
    return InvitePreviewResponse(
        school_name=found.school_name,
        full_name=found.full_name,
        roles=list(found.roles),
        state=found.state,
    )


@router.patch("/users/{user_id}", response_model=SchoolUserResponse)
async def update_user(
    user_id: UUID, body: UpdateUserRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> SchoolUserResponse:
    """Change a person's name, roles, capabilities or sections. Access changes sign them out
    everywhere so the new rights apply at once."""
    view = await uc.school_user_lifecycle.update(
        principal,
        user_id,
        UpdateSchoolUserCommand(
            full_name=body.full_name,
            roles=body.roles,
            capabilities=body.capabilities,
            section_ids=body.section_ids,
        ),
    )
    return SchoolUserResponse.model_validate(view)


@router.post("/users/{user_id}/deactivate", response_model=SchoolUserResponse)
async def deactivate_user(
    user_id: UUID, body: DeactivateUserRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> SchoolUserResponse:
    """Close the account of someone who has left. Their records stay."""
    view = await uc.school_user_lifecycle.deactivate(principal, user_id, reason=body.reason)
    return SchoolUserResponse.model_validate(view)


@router.post("/users/{user_id}/reactivate", response_model=SchoolUserResponse)
async def reactivate_user(
    user_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep
) -> SchoolUserResponse:
    view = await uc.school_user_lifecycle.reactivate(principal, user_id)
    return SchoolUserResponse.model_validate(view)


@router.post("/users/{user_id}/invite", response_model=SchoolUserResponse)
async def resend_invite(
    user_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep
) -> SchoolUserResponse:
    """Send a fresh invitation link; earlier links stop working."""
    view = await uc.school_user_lifecycle.resend_invite(principal, user_id)
    return SchoolUserResponse.model_validate(view)
