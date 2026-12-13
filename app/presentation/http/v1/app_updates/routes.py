"""Over-the-air updates for the mobile app, served the way ``expo-updates`` asks for them.

Phones call ``GET /app-updates/manifest`` on launch (Expo Updates protocol v1) and download the
files it names from ``GET /app-updates/assets/{hash}``. Both are public: the app has no sign-in
yet at that point, and every manifest is signed with the app's key, which phones check against
the certificate built into them.

The mobile repository's CI publishes with the publish token: it checks which files the server
lacks, uploads them, then posts the signed manifest.
"""

from __future__ import annotations

import secrets
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request, Response, status

from app.domain.app_updates.updates import UpdateKind
from app.domain.shared.errors import ValidationFailed
from app.presentation.http.dependencies.context import ClientInfoDep, UseCasesDep
from app.presentation.http.v1.app_updates.schemas import (
    AppUpdateList,
    AppUpdateResponse,
    CheckAssetsRequest,
    CheckAssetsResponse,
    PublishUpdateRequest,
)
from app.use_cases.app_updates.updates import PublishCommand, ServedUpdate

router = APIRouter(prefix="/app-updates", tags=["app updates"])

_PROTOCOL_HEADERS = {
    "expo-protocol-version": "1",
    "expo-sfv-version": "0",
    "cache-control": "private, max-age=0",
}


async def _publisher(
    uc: UseCasesDep,
    client: ClientInfoDep,
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    token = None
    if authorization and authorization[:7].lower() == "bearer ":
        token = authorization[7:].strip()
    await uc.app_updates.authorize(token, client_ip=client.ip_address)


Publisher = Annotated[None, Depends(_publisher)]


def _wants_multipart(accept: str | None) -> bool:
    if not accept:
        return True
    types = {part.split(";")[0].strip().lower() for part in accept.split(",")}
    return bool(types & {"multipart/mixed", "multipart/*", "*/*"})


def _multipart(name: str, served: ServedUpdate) -> Response:
    boundary = f"masms-{secrets.token_hex(16)}"
    extensions = '{"assetRequestHeaders":{}}'
    parts = [
        (
            f"--{boundary}\r\n"
            f'content-disposition: form-data; name="{name}"\r\n'
            "content-type: application/json; charset=utf-8\r\n"
            f"expo-signature: {served.signature}\r\n\r\n"
            f"{served.body}\r\n"
        ),
    ]
    if name == "manifest":
        parts.append(
            f"--{boundary}\r\n"
            'content-disposition: form-data; name="extensions"\r\n'
            "content-type: application/json\r\n\r\n"
            f"{extensions}\r\n"
        )
    parts.append(f"--{boundary}--\r\n")
    return Response(
        content="".join(parts).encode("utf-8"),
        media_type=f"multipart/mixed; boundary={boundary}",
        headers=_PROTOCOL_HEADERS,
    )


@router.get(
    "/manifest",
    responses={
        200: {"description": "The newest update (multipart/mixed, Expo Updates protocol v1)."},
        204: {"description": "No update for this runtime version, or the phone has it already."},
    },
)
async def manifest(
    uc: UseCasesDep,
    expo_protocol_version: Annotated[str | None, Header()] = None,
    expo_platform: Annotated[str | None, Header()] = None,
    expo_runtime_version: Annotated[str | None, Header()] = None,
    expo_current_update_id: Annotated[str | None, Header()] = None,
    accept: Annotated[str | None, Header()] = None,
    platform: Annotated[str | None, Query(max_length=16)] = None,
    runtime_version: Annotated[str | None, Query(alias="runtime-version", max_length=64)] = None,
) -> Response:
    """What ``expo-updates`` calls on app launch. Serves the newest signed manifest, or a signed
    roll-back-to-embedded directive, for the phone's platform and runtime version."""
    if (expo_protocol_version or "").strip() != "1":
        raise ValidationFailed(
            "Only Expo Updates protocol version 1 is served.", code="protocol_unsupported"
        )
    served = await uc.app_updates.latest(
        (expo_runtime_version or runtime_version or "").strip(),
        (expo_platform or platform or "").strip().lower(),
    )
    if served is None:
        return Response(status_code=status.HTTP_204_NO_CONTENT, headers=_PROTOCOL_HEADERS)
    current = (expo_current_update_id or "").strip().lower()
    if served.kind is UpdateKind.UPDATE and current == str(served.update_id):
        # The phone runs this update already: nothing to download.
        return Response(status_code=status.HTTP_204_NO_CONTENT, headers=_PROTOCOL_HEADERS)
    if _wants_multipart(accept):
        name = "manifest" if served.kind is UpdateKind.UPDATE else "directive"
        return _multipart(name, served)
    if served.kind is not UpdateKind.UPDATE:
        return Response(status_code=status.HTTP_406_NOT_ACCEPTABLE, headers=_PROTOCOL_HEADERS)
    return Response(
        content=served.body.encode("utf-8"),
        media_type="application/json; charset=utf-8",
        headers={**_PROTOCOL_HEADERS, "expo-signature": served.signature},
    )


@router.get("/assets/{hex_hash}")
async def asset(hex_hash: str, uc: UseCasesDep) -> Response:
    """One file of an update, by its SHA-256. Never changes, so it is cached for a year."""
    found, data = await uc.app_updates.asset(hex_hash)
    return Response(
        content=data,
        media_type=found.content_type,
        headers={"cache-control": "public, max-age=31536000, immutable"},
    )


# ---- publishing (the mobile repository's CI) -------------------------------------------------


@router.post("/assets/check", response_model=CheckAssetsResponse)
async def check_assets(
    body: CheckAssetsRequest, _: Publisher, uc: UseCasesDep
) -> CheckAssetsResponse:
    """Which of these files the server doesn't have yet. Needs the publish token."""
    return CheckAssetsResponse(missing=await uc.app_updates.missing(body.hashes))


@router.put("/assets/{hex_hash}", status_code=status.HTTP_204_NO_CONTENT)
async def upload_asset(hex_hash: str, request: Request, _: Publisher, uc: UseCasesDep) -> None:
    """Upload one file of an update as the raw request body, with its content type. The path
    names the file's SHA-256, which the server checks. Needs the publish token."""
    data = await request.body()
    await uc.app_updates.upload_asset(
        hex_hash, content_type=request.headers.get("content-type", ""), data=data
    )


@router.post("", response_model=AppUpdateResponse, status_code=status.HTTP_201_CREATED)
async def publish(body: PublishUpdateRequest, _: Publisher, uc: UseCasesDep) -> AppUpdateResponse:
    """Publish a signed manifest (``kind: update``) or a signed roll-back-to-embedded directive
    (``kind: rollback``). Phones on that platform and runtime version get it on their next launch.
    Upload the manifest's files first. Needs the publish token."""
    published = await uc.app_updates.publish(
        PublishCommand(
            platform=body.platform,
            runtime_version=body.runtime_version,
            kind=body.kind,
            body=body.body,
            signature=body.signature,
            message=body.message,
        )
    )
    return AppUpdateResponse.model_validate(published)


@router.get("", response_model=AppUpdateList)
async def history(
    _: Publisher,
    uc: UseCasesDep,
    platform: Annotated[str | None, Query(pattern="^(ios|android)$")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> AppUpdateList:
    """The most recent publishes, newest first. Needs the publish token."""
    items = await uc.app_updates.history(platform, limit=limit)
    return AppUpdateList(items=[AppUpdateResponse.model_validate(i) for i in items])
