"""Request and response bodies for publishing app updates."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import ConfigDict, Field

from app.presentation.http.v1.schemas import ApiModel


class CheckAssetsRequest(ApiModel):
    hashes: list[str] = Field(
        max_length=2000, description="SHA-256 (lowercase hex) of each file of the update."
    )


class CheckAssetsResponse(ApiModel):
    missing: list[str] = Field(description="The hashes the server doesn't have yet.")


class PublishUpdateRequest(ApiModel):
    # The body must reach the server byte for byte: it is what was signed.
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)

    platform: str = Field(pattern="^(ios|android)$")
    runtime_version: str = Field(min_length=1, max_length=64)
    kind: str = Field(pattern="^(update|rollback)$")
    body: str = Field(
        min_length=2,
        max_length=512 * 1024,
        description="The manifest (or rollBackToEmbedded directive) JSON, exactly as signed.",
    )
    signature: str = Field(
        min_length=8,
        max_length=4096,
        description='The expo-signature value, e.g. sig="...", keyid="main".',
    )
    message: str = Field(default="", max_length=300)


class AppUpdateResponse(ApiModel):
    id: UUID
    kind: str
    platform: str
    runtime_version: str
    message: str
    created_at: datetime


class AppUpdateList(ApiModel):
    items: list[AppUpdateResponse]
