from __future__ import annotations

from pathlib import Path

import pytest

from app.infrastructure.config.settings import Settings
from app.presentation.cli.__main__ import main


def test_generated_line_round_trips_through_a_dotenv_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["generate-jwt-key"]) == 0
    line = capsys.readouterr().out.strip()
    assert line.startswith('MASMS_JWT_PRIVATE_KEY_PEM="-----BEGIN PRIVATE KEY-----\\n')
    assert "\n" not in line
    env = tmp_path / ".env"
    env.write_text(line + "\n")
    settings = Settings(_env_file=env)  # type: ignore[call-arg]
    assert settings.jwt_private_key_pem is not None
    assert settings.jwt_private_key_pem.get_secret_value().startswith(
        "-----BEGIN PRIVATE KEY-----\n"
    )
