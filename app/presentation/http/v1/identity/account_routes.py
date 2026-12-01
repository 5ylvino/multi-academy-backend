"""Account security for both realms: forgot and reset password, change password, devices.

The same routes exist under ``/auth`` (school users) and ``/platform/auth`` (console staff).
"""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, status

from app.domain.identity.roles import Realm
from app.presentation.http.dependencies.auth import PlatformPrincipal, SchoolPrincipal
from app.presentation.http.dependencies.context import ClientInfoDep, UseCasesDep
from app.presentation.http.v1.identity.account_schemas import (
    ChangePasswordRequest,
    DeviceResponse,
    PlatformForgotPasswordRequest,
    ResetPasswordRequest,
    SchoolForgotPasswordRequest,
    SignedOutResponse,
)
from app.use_cases.identity.account import ForgotPasswordCommand, ResetPasswordCommand
from app.use_cases.shared.principal import Principal

school_router = APIRouter(prefix="/auth", tags=["school auth"])
platform_router = APIRouter(prefix="/platform/auth", tags=["platform auth"])

_ACCEPTED = {"status": "accepted"}


@school_router.post("/password/forgot", status_code=status.HTTP_202_ACCEPTED)
async def school_forgot_password(
    body: SchoolForgotPasswordRequest, uc: UseCasesDep, client: ClientInfoDep
) -> dict[str, str]:
    """Emails a reset link if the account exists. The answer is the same either way."""
    await uc.password_resets.request(
        ForgotPasswordCommand(
            realm=Realm.SCHOOL, email=body.email, school_slug=body.school, client=client
        )
    )
    return _ACCEPTED


@platform_router.post("/password/forgot", status_code=status.HTTP_202_ACCEPTED)
async def platform_forgot_password(
    body: PlatformForgotPasswordRequest, uc: UseCasesDep, client: ClientInfoDep
) -> dict[str, str]:
    """Emails a reset link if the account exists. The answer is the same either way."""
    await uc.password_resets.request(
        ForgotPasswordCommand(
            realm=Realm.PLATFORM, email=body.email, school_slug=None, client=client
        )
    )
    return _ACCEPTED


@school_router.post("/password/reset", status_code=status.HTTP_204_NO_CONTENT)
async def school_reset_password(
    body: ResetPasswordRequest, uc: UseCasesDep, client: ClientInfoDep
) -> None:
    """Set a new password from the emailed link; every device is signed out."""
    await uc.password_resets.reset(
        ResetPasswordCommand(
            realm=Realm.SCHOOL, token=body.token, new_password=body.password, client=client
        )
    )


@platform_router.post("/password/reset", status_code=status.HTTP_204_NO_CONTENT)
async def platform_reset_password(
    body: ResetPasswordRequest, uc: UseCasesDep, client: ClientInfoDep
) -> None:
    await uc.password_resets.reset(
        ResetPasswordCommand(
            realm=Realm.PLATFORM, token=body.token, new_password=body.password, client=client
        )
    )


async def _change(principal: Principal, body: ChangePasswordRequest, uc: UseCasesDep) -> int:
    return await uc.account_security.change_password(
        principal, current=body.current_password, new=body.new_password
    )


@school_router.post("/password", response_model=SignedOutResponse)
async def school_change_password(
    body: ChangePasswordRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> SignedOutResponse:
    """Change your password. This device stays signed in; the others are signed out."""
    return SignedOutResponse(other_devices_signed_out=await _change(principal, body, uc))


@platform_router.post("/password", response_model=SignedOutResponse)
async def platform_change_password(
    body: ChangePasswordRequest, principal: PlatformPrincipal, uc: UseCasesDep
) -> SignedOutResponse:
    return SignedOutResponse(other_devices_signed_out=await _change(principal, body, uc))


@school_router.get("/devices", response_model=list[DeviceResponse])
async def school_devices(principal: SchoolPrincipal, uc: UseCasesDep) -> list[DeviceResponse]:
    """Where you are signed in, newest first."""
    return [DeviceResponse.model_validate(d) for d in await uc.account_security.devices(principal)]


@platform_router.get("/devices", response_model=list[DeviceResponse])
async def platform_devices(principal: PlatformPrincipal, uc: UseCasesDep) -> list[DeviceResponse]:
    return [DeviceResponse.model_validate(d) for d in await uc.account_security.devices(principal)]


@school_router.delete("/devices/{device_id}", status_code=status.HTTP_204_NO_CONTENT)
async def school_sign_out_device(
    device_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep
) -> None:
    await uc.account_security.sign_out_device(principal, device_id)


@platform_router.delete("/devices/{device_id}", status_code=status.HTTP_204_NO_CONTENT)
async def platform_sign_out_device(
    device_id: UUID, principal: PlatformPrincipal, uc: UseCasesDep
) -> None:
    await uc.account_security.sign_out_device(principal, device_id)


@school_router.post("/devices/sign-out-others", response_model=SignedOutResponse)
async def school_sign_out_others(principal: SchoolPrincipal, uc: UseCasesDep) -> SignedOutResponse:
    count = await uc.account_security.sign_out_others(principal)
    return SignedOutResponse(other_devices_signed_out=count)


@platform_router.post("/devices/sign-out-others", response_model=SignedOutResponse)
async def platform_sign_out_others(
    principal: PlatformPrincipal, uc: UseCasesDep
) -> SignedOutResponse:
    count = await uc.account_security.sign_out_others(principal)
    return SignedOutResponse(other_devices_signed_out=count)
