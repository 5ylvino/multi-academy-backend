from __future__ import annotations

import base64
from typing import Any

import pytest
from pydantic import SecretStr

from app.infrastructure.config.settings import Environment, Settings, normalize_database_url
from app.infrastructure.security.secret_box import generate_key
from app.infrastructure.security.tokens import generate_private_key_pem


def _production(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "environment": Environment.PRODUCTION,
        "jwt_private_key_pem": SecretStr(generate_private_key_pem()),
        "secret_pepper": SecretStr("p" * 40),
        "trusted_hosts": ["api.mas.ng"],
        "email_provider": "smtp",
        "data_keys": {"d1": SecretStr(generate_key())},
        "data_key_id": "d1",
        "object_store": "s3",
        "public_api_url": "https://api.mas.ng",
        "payments_allow_test_keys": False,
        "object_store_endpoint": "https://br-x.storage.c-2.us-east-2.aws.neon.tech",
        "object_store_access_key_id": "nak_live_x",
        "object_store_secret_access_key": SecretStr("nsk_live_x"),
        "platform_bank_transfer_details": "GTBank 0123456789, MA-SMS Ltd",
        "database_url": SecretStr("postgresql+asyncpg://masms_app:x@db/masms"),
        "console_database_url": SecretStr("postgresql+asyncpg://masms_console:y@db/masms"),
    }
    base.update(overrides)
    # Ignore the developer's own .env so these checks give the same result on every machine.
    return Settings(_env_file=None, **base)  # type: ignore[call-arg]


def test_safe_production_settings_load() -> None:
    assert _production().platform_mfa_required is True


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"console_database_url": None}, "MASMS_CONSOLE_DATABASE_URL is required"),
        (
            {"console_database_url": SecretStr("postgresql+asyncpg://masms_app:x@db/masms")},
            "must use its own role",
        ),
        ({"data_keys": {}}, "MASMS_DATA_KEYS"),
        ({"platform_mfa_required": False}, "MFA_REQUIRED"),
        ({"jwt_private_key_pem": None}, "JWT_PRIVATE_KEY"),
        ({"secret_pepper": SecretStr("dev-only-short")}, "PEPPER"),
        ({"trusted_hosts": ["*"]}, "TRUSTED_HOSTS"),
        ({"email_provider": "log"}, "EMAIL_PROVIDER"),
        ({"object_store": "local"}, "OBJECT_STORE must be s3"),
        ({"object_store_endpoint": None}, "OBJECT_STORE_ENDPOINT"),
        (
            {"platform_bank_transfer_details": "Bank name, account number, account name"},
            "BANK_TRANSFER_DETAILS",
        ),
        ({"payments_allow_test_keys": True}, "ALLOW_TEST_KEYS"),
        ({"public_api_url": "http://api.mas.ng"}, "https"),
    ],
)
def test_unsafe_production_settings_are_refused(override: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        _production(**override)


def test_dev_key_seed_is_deterministic() -> None:
    seed = b"s" * 32
    assert generate_private_key_pem(seed) == generate_private_key_pem(seed)
    assert generate_private_key_pem() != generate_private_key_pem()


def test_neon_env_names_are_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_ENDPOINT_URL_S3", "https://br-y.storage.c-2.us-east-2.aws.neon.tech")
    monkeypatch.setenv("AWS_REGION", "eu-central-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "nak_live_y")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "nsk_live_y")
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.object_store_endpoint == "https://br-y.storage.c-2.us-east-2.aws.neon.tech"
    assert settings.object_store_region == "eu-central-1"
    assert settings.object_store_access_key_id == "nak_live_y"
    assert settings.object_store_secret_access_key is not None
    assert settings.object_store_secret_access_key.get_secret_value() == "nsk_live_y"


def test_production_refuses_test_payment_keys_and_plain_http() -> None:
    with pytest.raises(ValueError, match="PAYMENTS_ALLOW_TEST_KEYS"):
        _production(payments_allow_test_keys=True)
    with pytest.raises(ValueError, match="PUBLIC_API_URL"):
        _production(public_api_url="http://api.mas.ng")


def test_production_platform_billing_needs_a_way_to_pay() -> None:
    with pytest.raises(ValueError, match="BANK_TRANSFER_DETAILS"):
        _production(platform_bank_transfer_details=None)
    with pytest.raises(ValueError, match="both platform Paystack keys"):
        _production(platform_paystack_secret_key=SecretStr("sk_live_" + "x" * 40))
    with pytest.raises(ValueError, match="live key"):
        _production(
            platform_paystack_secret_key=SecretStr("sk_test_" + "x" * 40),
            platform_paystack_public_key="pk_test_" + "x" * 40,
        )
    live = _production(
        platform_bank_transfer_details=None,
        platform_paystack_secret_key=SecretStr("sk_live_" + "x" * 40),
        platform_paystack_public_key="pk_live_" + "x" * 40,
    )
    assert live.effective_platform_pay_page_url.endswith("/billing/pay")


@pytest.mark.parametrize(
    ("pasted", "expected"),
    [
        (
            "postgresql://u:p@ep-x.neon.tech/masms?sslmode=require&channel_binding=require",
            "postgresql+asyncpg://u:p@ep-x.neon.tech/masms?ssl=require",
        ),
        ("postgres://u:p@db:5432/masms", "postgresql+asyncpg://u:p@db:5432/masms"),
        (
            "postgresql+asyncpg://u:p@db/masms?sslmode=verify-full",
            "postgresql+asyncpg://u:p@db/masms?ssl=verify-full",
        ),
        (
            "postgresql+asyncpg://u:p@db/masms?ssl=require&sslmode=disable",
            "postgresql+asyncpg://u:p@db/masms?ssl=require",
        ),
        (
            "postgresql+asyncpg://u:p%40x@db/masms?application_name=api",
            "postgresql+asyncpg://u:p%40x@db/masms?application_name=api",
        ),
        ("postgresql+asyncpg://u:p@db/masms", "postgresql+asyncpg://u:p@db/masms"),
    ],
)
def test_database_urls_are_normalised_for_asyncpg(pasted: str, expected: str) -> None:
    assert normalize_database_url(pasted) == expected


def test_every_database_url_setting_is_normalised() -> None:
    neon = "postgresql://u:p@ep-x.neon.tech/masms?sslmode=require&channel_binding=require"
    s = Settings(
        database_url=neon,
        database_read_url=neon,
        console_database_url=neon,
        migration_database_url=neon,
    )
    for value in (
        s.database_url,
        s.database_read_url,
        s.console_database_url,
        s.migration_database_url,
    ):
        assert value is not None
        assert (
            value.get_secret_value() == "postgresql+asyncpg://u:p@ep-x.neon.tech/masms?ssl=require"
        )


def test_unknown_ai_provider_names_the_allowed_values() -> None:
    with pytest.raises(ValueError, match=r"one of: none, anthropic \(got 'openai'\)"):
        Settings(ai_tutor_provider="openai")


def _escaped(pem: str) -> str:
    return pem.strip().replace("\n", "\\n")


@pytest.mark.parametrize("blank", ["", "   ", '""'])
def test_empty_jwt_key_means_unset(blank: str) -> None:
    assert Settings(jwt_private_key_pem=blank).jwt_private_key_pem is None


@pytest.mark.parametrize(
    "form",
    [
        lambda pem: pem,
        lambda pem: _escaped(pem),
        lambda pem: f'"{_escaped(pem)}\\n"',
        lambda pem: base64.b64encode(pem.encode()).decode(),
    ],
    ids=["multi-line", "escaped", "quoted-escaped", "base64"],
)
def test_jwt_key_is_accepted_in_pasted_forms(form: Any) -> None:
    pem = generate_private_key_pem()
    s = Settings(jwt_private_key_pem=form(pem))
    assert s.jwt_private_key_pem is not None
    assert s.jwt_private_key_pem.get_secret_value() == pem


@pytest.mark.parametrize(
    "broken",
    ["-----BEGIN PRIVATE KEY-----", "not a key at all"],
    ids=["first-line-only", "garbage"],
)
def test_broken_jwt_key_names_the_variable_and_the_fix(broken: str) -> None:
    with pytest.raises(ValueError, match="MASMS_JWT_PRIVATE_KEY_PEM") as info:
        Settings(jwt_private_key_pem=broken)
    assert "generate-jwt-key" in str(info.value)


def test_non_ed25519_jwt_key_is_rejected() -> None:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    pem = (
        ec.generate_private_key(ec.SECP256R1())
        .private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        .decode()
    )
    with pytest.raises(ValueError, match="must be an Ed25519 key"):
        Settings(jwt_private_key_pem=pem)
