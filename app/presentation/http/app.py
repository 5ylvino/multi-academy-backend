"""FastAPI application factory."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app import __version__
from app.domain.app_updates.updates import MAX_ASSET_BYTES
from app.infrastructure.config.settings import Settings, get_settings
from app.infrastructure.container import Container, build_container
from app.infrastructure.observability.logging import configure_logging
from app.presentation.http.errors import install_error_handlers
from app.presentation.http.middleware import BodySizeLimitMiddleware, RequestContextMiddleware
from app.presentation.http.v1.router import api_router
from app.presentation.http.v1.system.routes import router as system_router

_log = structlog.get_logger(__name__)


async def _warn_if_schema_behind(container: Container) -> None:
    """Say at startup, not on some later request's 500, that migrations haven't been applied."""
    try:
        status = await container.schema_status()
    except Exception as exc:  # the database being down is readiness's to report
        _log.warning("schema_check_skipped", error=type(exc).__name__)
        return
    if status != "ok":
        _log.error("schema_behind", detail=status)


def create_app(settings: Settings | None = None, *, container: Container | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, json=settings.log_json)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.container = container or build_container(settings, role="api")
        await _warn_if_schema_behind(app.state.container)
        try:
            yield
        finally:
            await app.state.container.aclose()

    docs = settings.docs_enabled
    app = FastAPI(
        title=settings.app_name,
        version=__version__,
        lifespan=lifespan,
        docs_url="/docs" if docs else None,
        redoc_url=None,
        openapi_url="/openapi.json" if docs else None,
    )
    install_error_handlers(app)

    origins = sorted(set(settings.cors_school_origins) | set(settings.cors_platform_origins))
    if origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
            allow_headers=["Authorization", "Content-Type", "X-Request-Id", "Idempotency-Key"],
            expose_headers=["X-Request-Id", "Retry-After"],
            max_age=600,
        )
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.trusted_hosts)
    app.add_middleware(
        BodySizeLimitMiddleware,
        default_limit=2 * 1024 * 1024,
        upload_limit=6 * 1024 * 1024,
        # App update files (the JavaScript bundle is several MB), uploaded by CI with a token.
        large_paths=("/api/v1/app-updates/assets/",),
        large_limit=MAX_ASSET_BYTES + 1024,
    )
    app.add_middleware(
        RequestContextMiddleware,
        metrics_enabled=settings.metrics_enabled,
        trusted_proxy_hops=settings.trusted_proxy_hops,
    )

    app.include_router(system_router)
    app.include_router(api_router, prefix="/api/v1")
    return app
