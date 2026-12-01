"""Two-step verification for school users.

Required for the director, school admin, bursar and IT admin; anyone else can turn it on.
Sign-in, email verification and invite acceptance return a challenge instead of a session when
a second step is needed: ``next_step`` "verify" (enter a code) or "enrol" (set up the app).
"""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, status

from app.presentation.http.dependencies.auth import SchoolPrincipal
from app.presentation.http.dependencies.context import ClientInfoDep, UseCasesDep
from app.presentation.http.v1.identity.mfa_schemas import (
    MfaCodeRequest,
    MfaEnrolledResponse,
    MfaEnrolRequest,
    MfaSetupResponse,
    MfaVerifyRequest,
    RecoveryCodesResponse,
    RegenerateCodesRequest,
)
from app.presentation.http.v1.identity.schemas import SessionResponse
from app.use_cases.identity.mfa import ConfirmMfaCommand, VerifyMfaCommand

router = APIRouter(tags=["school auth"])


@router.post("/auth/mfa/verify", response_model=SessionResponse)
async def verify(body: MfaVerifyRequest, uc: UseCasesDep, client: ClientInfoDep) -> SessionResponse:
    """Finish sign-in with an app code or a recovery code."""
    issued = await uc.school_verify_mfa(
        VerifyMfaCommand(challenge_token=body.challenge_token, code=body.code, client=client)
    )
    return SessionResponse.of(issued)


@router.post("/auth/mfa/enrolment", response_model=MfaSetupResponse)
async def start_enrolment(body: MfaEnrolRequest, uc: UseCasesDep) -> MfaSetupResponse:
    """For an "enrol" challenge: the secret to add to the authenticator app."""
    return MfaSetupResponse.model_validate(
        await uc.school_start_mfa_enrolment(body.challenge_token)
    )


@router.post("/auth/mfa/enrolment/confirm", response_model=MfaEnrolledResponse)
async def confirm_enrolment(
    body: MfaVerifyRequest, uc: UseCasesDep, client: ClientInfoDep
) -> MfaEnrolledResponse:
    result = await uc.school_confirm_mfa_enrolment(
        ConfirmMfaCommand(challenge_token=body.challenge_token, code=body.code, client=client)
    )
    return MfaEnrolledResponse(
        session=SessionResponse.of(result.session), recovery_codes=result.recovery_codes
    )


@router.post("/auth/mfa/setup", response_model=MfaSetupResponse)
async def start_setup(principal: SchoolPrincipal, uc: UseCasesDep) -> MfaSetupResponse:
    """Turn on two-step verification from account settings."""
    return MfaSetupResponse.model_validate(await uc.start_mfa_setup(principal))


@router.post("/auth/mfa/setup/confirm", response_model=RecoveryCodesResponse)
async def confirm_setup(
    body: MfaCodeRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> RecoveryCodesResponse:
    return RecoveryCodesResponse(recovery_codes=await uc.confirm_mfa_setup(principal, body.code))


@router.post("/auth/mfa/disable", status_code=status.HTTP_204_NO_CONTENT)
async def disable(body: MfaCodeRequest, principal: SchoolPrincipal, uc: UseCasesDep) -> None:
    """Turn it off again (not for roles that must keep it)."""
    await uc.disable_mfa(principal, body.code)


@router.post("/auth/mfa/recovery-codes", response_model=RecoveryCodesResponse)
async def regenerate_codes(
    body: RegenerateCodesRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> RecoveryCodesResponse:
    codes = await uc.school_regenerate_recovery_codes(principal, body.code)
    return RecoveryCodesResponse(recovery_codes=codes)


@router.post("/users/{user_id}/mfa/reset", status_code=status.HTTP_204_NO_CONTENT)
async def reset_user_mfa(user_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep) -> None:
    """For a lost phone: clears the person's factor and signs them out everywhere."""
    await uc.reset_school_mfa(principal, user_id)
