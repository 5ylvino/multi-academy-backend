"""Account security models: password reset and change, signed-in devices."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import EmailStr, Field

from app.presentation.http.v1.schemas import ApiModel

Password = Field(min_length=1, max_length=128)


class SchoolForgotPasswordRequest(ApiModel):
    school: str = Field(min_length=3, max_length=63, description="The school's link name (slug).")
    email: EmailStr


class PlatformForgotPasswordRequest(ApiModel):
    email: EmailStr


class ResetPasswordRequest(ApiModel):
    token: str = Field(min_length=16, max_length=128, description="From the reset email link")
    password: str = Password


class ChangePasswordRequest(ApiModel):
    current_password: str = Password
    new_password: str = Password


class SignedOutResponse(ApiModel):
    other_devices_signed_out: int


class DeviceResponse(ApiModel):
    id: UUID
    started_at: datetime
    last_active_at: datetime
    expires_at: datetime
    user_agent: str | None
    ip_address: str | None
    current: bool
