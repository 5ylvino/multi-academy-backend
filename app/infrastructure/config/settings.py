"""Runtime settings, loaded from environment variables (prefix ``MASMS_``)."""

from __future__ import annotations

import base64
import binascii
from enum import StrEnum
from functools import lru_cache
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

#: libpq query options that asyncpg rejects, and what to do with them. Neon, Supabase and most
#: hosts hand out libpq-style URLs (``?sslmode=require&channel_binding=require``).
_LIBPQ_ONLY_OPTIONS = frozenset({"channel_binding", "gssencmode", "target_session_attrs"})


def normalize_database_url(url: str) -> str:
    """Make a pasted PostgreSQL URL usable by SQLAlchemy's asyncpg driver.

    ``postgres://`` and ``postgresql://`` become ``postgresql+asyncpg://``; libpq's ``sslmode``
    becomes asyncpg's ``ssl`` (same values: disable, allow, prefer, require, verify-ca,
    verify-full); libpq-only options asyncpg doesn't accept are dropped. TLS is still
    negotiated, so ``sslmode=require`` keeps the connection encrypted.
    """
    parts = urlsplit(url.strip())
    scheme = parts.scheme
    if scheme in {"postgres", "postgresql"}:
        scheme = "postgresql+asyncpg"
    if not scheme.startswith("postgresql"):
        return url
    query: list[tuple[str, str]] = []
    has_ssl = False
    sslmode: str | None = None
    for key, value in parse_qsl(parts.query, keep_blank_values=True):
        if key == "sslmode":
            sslmode = value
        elif key in _LIBPQ_ONLY_OPTIONS:
            continue
        else:
            has_ssl = has_ssl or key == "ssl"
            query.append((key, value))
    if sslmode is not None and not has_ssl:
        query.append(("ssl", sslmode))
    return urlunsplit((scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


_JWT_KEY_HELP = (
    "Put the key on one line with \\n between lines, in double quotes, or run "
    "`uv run python -m app.presentation.cli generate-jwt-key` and paste its output. "
    "Outside production you can leave MASMS_JWT_PRIVATE_KEY_PEM unset."
)


def normalize_certificate_pem(value: str) -> str | None:
    """The app update certificate, as PEM. Accepts literal ``\\n`` and base64 of the PEM."""
    text = value.strip().strip("'\"").strip()
    if not text:
        return None
    text = text.replace("\\r\\n", "\n").replace("\\n", "\n")
    if "-----BEGIN" not in text:
        try:
            text = base64.b64decode("".join(text.split()), validate=True).decode()
        except (binascii.Error, UnicodeDecodeError, ValueError):
            raise ValueError(
                "MASMS_APP_UPDATES_CERTIFICATE_PEM is neither a PEM certificate nor base64 of one"
            ) from None
    if not text.endswith("\n"):
        text += "\n"
    try:
        x509.load_pem_x509_certificate(text.encode())
    except ValueError:
        raise ValueError(
            "MASMS_APP_UPDATES_CERTIFICATE_PEM could not be read as a PEM certificate. Use the "
            "mobile app's certs/certificate.pem."
        ) from None
    return text


def normalize_private_key_pem(value: str) -> str | None:
    """Accept the JWT signing key in the forms people paste into .env files and secret stores.

    Empty means unset. Surrounding quotes are dropped, literal ``\\n`` becomes a newline, and a
    base64-encoded PEM is decoded. The result must be an Ed25519 private key in PEM form.
    """
    text = value.strip().strip("'\"").strip()
    if not text:
        return None
    text = text.replace("\\r\\n", "\n").replace("\\n", "\n")
    if "-----BEGIN" not in text:
        try:
            text = base64.b64decode("".join(text.split()), validate=True).decode()
        except (binascii.Error, UnicodeDecodeError, ValueError):
            raise ValueError(
                "MASMS_JWT_PRIVATE_KEY_PEM is neither a PEM key nor base64 of one. " + _JWT_KEY_HELP
            ) from None
    if not text.endswith("\n"):
        text += "\n"
    try:
        key = serialization.load_pem_private_key(text.encode(), password=None)
    except (ValueError, TypeError):
        raise ValueError(
            "MASMS_JWT_PRIVATE_KEY_PEM could not be read as a PEM private key (often only its "
            "first line made it into .env). " + _JWT_KEY_HELP
        ) from None
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("MASMS_JWT_PRIVATE_KEY_PEM must be an Ed25519 key. " + _JWT_KEY_HELP)
    return text


#: The placeholder in .env.example; production refuses to show it to schools as real details.
_EXAMPLE_BANK_DETAILS = "Bank name, account number, account name"


class Environment(StrEnum):
    DEVELOPMENT = "development"
    TEST = "test"
    STAGING = "staging"
    PRODUCTION = "production"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="MASMS_", env_file=".env", extra="ignore", populate_by_name=True
    )

    environment: Environment = Environment.DEVELOPMENT
    app_name: str = "MA-SMS Platform API"
    log_level: str = "INFO"
    log_json: bool = True

    # Database. The app role must NOT be a superuser, or row-level security is bypassed.
    database_url: SecretStr = SecretStr(
        "postgresql+asyncpg://masms_app:masms_app@localhost:5432/masms"
    )
    #: The owner role that ``alembic upgrade`` connects as. Only migrations read it.
    migration_database_url: SecretStr | None = None
    database_read_url: SecretStr | None = None
    #: The owner console's role (``masms_console``): the only one that can reach the console
    #: schema and lift tenant isolation for platform-wide work. Unset in development, the app
    #: URL is used, which works only if that role is a member of ``masms_console``.
    console_database_url: SecretStr | None = None
    database_pool_size: int = Field(default=20, ge=1, le=200)
    database_max_overflow: int = Field(default=10, ge=0, le=200)
    database_pool_timeout: float = 5.0
    database_statement_timeout_ms: int = 15_000
    #: Set behind PgBouncer in transaction mode (disables the prepared-statement cache).
    database_pgbouncer: bool = False

    redis_url: SecretStr = SecretStr("redis://localhost:6379/0")

    # Tokens: Ed25519 private key (PEM). Previous public keys keep old tokens valid in rotation.
    jwt_private_key_pem: SecretStr | None = None
    jwt_key_id: str = "k1"
    jwt_previous_public_keys: dict[str, str] = Field(default_factory=dict)
    jwt_issuer: str = "https://api.mas.ng"
    access_token_ttl_seconds: int = Field(default=900, ge=60, le=3600)
    refresh_token_ttl_days: int = Field(default=30, ge=1, le=90)
    platform_refresh_token_ttl_hours: int = Field(default=12, ge=1, le=72)
    #: HMAC key for refresh tokens and verification codes. 32+ random bytes.
    secret_pepper: SecretStr = SecretStr("dev-only-pepper-change-me-0123456789abcdef")

    #: AES-256-GCM keys (base64url, 32 bytes) for secrets read back later, e.g. MFA seeds.
    #: ``data_keys`` maps key id -> key; ``data_key_id`` picks the one new data is sealed with.
    data_keys: dict[str, SecretStr] = Field(default_factory=dict)
    data_key_id: str = "d1"
    #: Owner-console staff must use an authenticator app. Only tests may turn this off.
    platform_mfa_required: bool = True
    mfa_issuer: str = "MA-SMS Console"
    #: Name school users see in their authenticator app.
    school_mfa_issuer: str = "MA-SMS"

    cors_school_origins: list[str] = Field(default_factory=list)
    cors_platform_origins: list[str] = Field(default_factory=list)
    trusted_hosts: list[str] = Field(default_factory=lambda: ["*"])
    #: Number of reverse proxies in front of the app whose X-Forwarded-For we trust.
    trusted_proxy_hops: int = 1

    default_plan_code: str = "starter"
    trial_days: int = 30

    #: Public base URL of the school web app; invite and reset links point here.
    school_app_url: str = "http://localhost:3000"
    #: Public base URL of the owner console; console password reset links point here.
    console_app_url: str = "http://localhost:3001"
    #: Public base URL of this API; payment providers send webhooks here.
    public_api_url: str = "http://localhost:8000"
    #: Where the provider sends the parent back after paying. Defaults to the school app.
    payment_callback_url: str | None = None
    paystack_base_url: str = "https://api.paystack.co"
    #: Accept providers' test keys (sk_test_...). Never in production.
    payments_allow_test_keys: bool = True

    # Platform billing: how schools pay the platform for their plan. Online payment uses the
    # platform's own Paystack account; leave the keys unset to take bank transfers only.
    platform_paystack_public_key: str | None = None
    platform_paystack_secret_key: SecretStr | None = None
    #: Shown on invoices and emails, e.g. "GTBank 0123456789, MA-SMS Ltd".
    platform_bank_transfer_details: str | None = None
    #: Page (school app) that opens an invoice from its emailed pay link.
    platform_pay_page_url: str | None = None

    email_provider: str = "log"  # "log" | "smtp"
    email_from_address: str = "no-reply@mas.ng"
    email_from_name: str = "MA-SMS"
    #: Where new demo and contact requests from the website are announced. Unset: console only.
    sales_inbox_email: str | None = None
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: SecretStr | None = None
    smtp_starttls: bool = True

    # Private files (payment receipts, photos). Production uses Neon Object Storage, which is
    # S3-compatible: endpoint, region and keys come from the branch's storage credential.
    object_store: str = "local"  # "local" | "s3"
    object_store_path: str = "./var/objects"
    # The AWS_* names are what `neon env pull` writes, so Neon's values work unchanged.
    object_store_endpoint: str | None = Field(
        default=None,
        validation_alias=AliasChoices("MASMS_OBJECT_STORE_ENDPOINT", "AWS_ENDPOINT_URL_S3"),
    )
    object_store_region: str = Field(
        default="us-east-2",
        validation_alias=AliasChoices("MASMS_OBJECT_STORE_REGION", "AWS_REGION"),
    )
    object_store_bucket: str = "masms-private"
    object_store_access_key_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("MASMS_OBJECT_STORE_ACCESS_KEY_ID", "AWS_ACCESS_KEY_ID"),
    )
    object_store_secret_access_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "MASMS_OBJECT_STORE_SECRET_ACCESS_KEY", "AWS_SECRET_ACCESS_KEY"
        ),
    )

    # The AI tutor. "anthropic" uses Claude through the official SDK; "none" leaves the tutor
    # off (its routes answer 502 provider_unavailable) while the rest of the app runs.
    ai_tutor_provider: str = "none"  # "none" | "anthropic"
    anthropic_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("MASMS_ANTHROPIC_API_KEY", "ANTHROPIC_API_KEY"),
    )
    ai_tutor_model: str = "claude-opus-5-5"
    #: Thinking depth: "low" | "medium" | "high". Tutoring chat does well at medium.
    ai_tutor_effort: str = "medium"
    ai_tutor_timeout_seconds: float = Field(default=60.0, ge=5, le=300)
    # Video search for the tutor's picks. "youtube" uses the YouTube Data API v3.
    video_search_provider: str = "none"  # "none" | "youtube"
    youtube_api_key: SecretStr | None = None
    #: Where the videos are watched, for relevance (ISO 3166-1 alpha-2).
    video_region: str = "NG"
    # Push notifications to the mobile app. "expo" sends through Expo's push service; the app's
    # EAS project holds the Apple and Google credentials. The access token is needed only when
    # "enhanced push security" is on in that project.
    push_provider: str = "none"  # "none" | "expo"
    expo_access_token: SecretStr | None = None
    # Over-the-air app updates (Expo Updates protocol), published by the mobile repo's CI.
    # The certificate is the app's public code signing certificate (PEM, or base64 of it); the
    # token is what CI sends to publish. Publishing stays off until both are set.
    app_updates_certificate_pem: str | None = None
    app_updates_publish_token: SecretStr | None = None

    metrics_enabled: bool = True
    docs_enabled: bool = True

    @field_validator(
        "database_url",
        "database_read_url",
        "console_database_url",
        "migration_database_url",
        mode="before",
    )
    @classmethod
    def _asyncpg_url(cls, v: object) -> object:
        raw = v.get_secret_value() if isinstance(v, SecretStr) else v
        return normalize_database_url(raw) if isinstance(raw, str) and raw else v

    @field_validator("jwt_private_key_pem", mode="before")
    @classmethod
    def _jwt_key(cls, v: object) -> object:
        raw = v.get_secret_value() if isinstance(v, SecretStr) else v
        if not isinstance(raw, str):
            return v
        pem = normalize_private_key_pem(raw)
        return None if pem is None else SecretStr(pem)

    @field_validator("app_updates_certificate_pem", mode="before")
    @classmethod
    def _update_cert(cls, v: object) -> object:
        return normalize_certificate_pem(v) if isinstance(v, str) else v

    @field_validator("app_updates_publish_token", mode="before")
    @classmethod
    def _update_token(cls, v: object) -> object:
        raw = v.get_secret_value() if isinstance(v, SecretStr) else v
        if not isinstance(raw, str):
            return v
        raw = raw.strip()
        if not raw:
            return None
        if len(raw) < 32:
            raise ValueError("MASMS_APP_UPDATES_PUBLISH_TOKEN must be 32+ random characters")
        return SecretStr(raw)

    @field_validator("log_level")
    @classmethod
    def _upper(cls, v: str) -> str:
        return v.upper()

    @property
    def effective_payment_callback_url(self) -> str:
        return (
            self.payment_callback_url or f"{self.school_app_url.rstrip('/')}/fees/payments/return"
        )

    @property
    def effective_platform_pay_page_url(self) -> str:
        return self.platform_pay_page_url or f"{self.school_app_url.rstrip('/')}/billing/pay"

    @property
    def is_production(self) -> bool:
        return self.environment in {Environment.PRODUCTION, Environment.STAGING}

    @model_validator(mode="after")
    def _ai_providers(self) -> Settings:
        if self.ai_tutor_provider not in {"none", "anthropic"}:
            raise ValueError(
                "MASMS_AI_TUTOR_PROVIDER must be one of: none, anthropic "
                f"(got {self.ai_tutor_provider!r})"
            )
        if self.ai_tutor_provider == "anthropic" and self.anthropic_api_key is None:
            raise ValueError("MASMS_ANTHROPIC_API_KEY is required for the anthropic tutor")
        if self.ai_tutor_effort not in {"low", "medium", "high"}:
            raise ValueError(
                "MASMS_AI_TUTOR_EFFORT must be one of: low, medium, high "
                f"(got {self.ai_tutor_effort!r})"
            )
        if self.video_search_provider not in {"none", "youtube"}:
            raise ValueError(
                "MASMS_VIDEO_SEARCH_PROVIDER must be one of: none, youtube "
                f"(got {self.video_search_provider!r})"
            )
        if self.video_search_provider == "youtube" and self.youtube_api_key is None:
            raise ValueError("MASMS_YOUTUBE_API_KEY is required for YouTube search")
        if self.push_provider not in {"none", "expo"}:
            raise ValueError(
                f"MASMS_PUSH_PROVIDER must be one of: none, expo (got {self.push_provider!r})"
            )
        return self

    @model_validator(mode="after")
    def _production_guards(self) -> Settings:
        if not self.is_production:
            return self
        problems: list[str] = []
        if self.jwt_private_key_pem is None:
            problems.append("MASMS_JWT_PRIVATE_KEY_PEM is required")
        if self.console_database_url is None:
            problems.append("MASMS_CONSOLE_DATABASE_URL is required (the masms_console role)")
        elif self.console_database_url.get_secret_value() == self.database_url.get_secret_value():
            problems.append("MASMS_CONSOLE_DATABASE_URL must use its own role, not the app's")
        if (
            "dev-only" in self.secret_pepper.get_secret_value()
            or len(self.secret_pepper.get_secret_value()) < 32
        ):
            problems.append("MASMS_SECRET_PEPPER must be 32+ random characters")
        if self.data_key_id not in self.data_keys:
            problems.append("MASMS_DATA_KEYS must include MASMS_DATA_KEY_ID")
        if not self.platform_mfa_required:
            problems.append("MASMS_PLATFORM_MFA_REQUIRED cannot be off")
        if "*" in self.trusted_hosts:
            problems.append("MASMS_TRUSTED_HOSTS must list real host names")
        if self.email_provider == "log":
            problems.append("MASMS_EMAIL_PROVIDER must be a real provider")
        if self.object_store != "s3":
            problems.append("MASMS_OBJECT_STORE must be s3 (Neon Object Storage)")
        elif not (
            self.object_store_endpoint
            and self.object_store_access_key_id
            and self.object_store_secret_access_key
        ):
            problems.append("MASMS_OBJECT_STORE_ENDPOINT and its access keys are required")
        if self.environment is Environment.PRODUCTION and self.payments_allow_test_keys:
            problems.append("MASMS_PAYMENTS_ALLOW_TEST_KEYS must be false in production")
        platform_key = self.platform_paystack_secret_key
        if (
            self.environment is Environment.PRODUCTION
            and platform_key is not None
            and platform_key.get_secret_value().startswith("sk_test_")
        ):
            problems.append("MASMS_PLATFORM_PAYSTACK_SECRET_KEY must be a live key in production")
        if (platform_key is None) != (self.platform_paystack_public_key is None):
            problems.append("Set both platform Paystack keys, or neither")
        if platform_key is None and not self.platform_bank_transfer_details:
            problems.append("Set platform Paystack keys or MASMS_PLATFORM_BANK_TRANSFER_DETAILS")
        if (self.platform_bank_transfer_details or "").strip() == _EXAMPLE_BANK_DETAILS:
            problems.append(
                "MASMS_PLATFORM_BANK_TRANSFER_DETAILS still holds the .env.example placeholder"
            )
        if not self.public_api_url.startswith("https://"):
            problems.append("MASMS_PUBLIC_API_URL must be an https URL")
        if problems:
            raise ValueError("Unsafe production settings: " + "; ".join(problems))
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
