"""End-to-end smoke pass against a running API and outbox worker.

Registers a school the way a person would (the verification email is read from the worker's
JSON log, the director enrols an authenticator), then calls every operation in the OpenAPI
document as that director: path and query parameters are filled from their schemas, writes get
an empty JSON body. Nothing may answer 5xx, and every error must be a problem document with a
stable ``code``. Operations that would end the session are skipped and listed.

    uv run python -m tests.e2e.smoke --base-url http://localhost:8000 --mail-log worker.log

Use a throwaway database: it creates a school and leaves it there.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import re
import sys
import time
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx

from app.domain.identity import totp

PASSWORD = "Correct-Horse-Battery-9"
LEVELS = [f"p{n}" for n in range(1, 7)] + ["jss1", "jss2", "jss3", "ss1", "ss2", "ss3"]
#: Operations that would sign the director out or change how they sign in.
SKIP = re.compile(r"sign-out|/auth/sessions|/account/password|/mfa|password-reset|/deactivate")


WAIT_SECONDS = 30.0


async def _code_from_log(log: Path, email: str) -> str:
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        text = await asyncio.to_thread(log.read_text, errors="replace")
        for line in reversed(text.splitlines()):
            if '"email.logged"' not in line:
                continue
            entry = json.loads(line)
            if email in str(entry.get("to")):
                found = re.search(r"\b(\d{6})\b", str(entry.get("body", "")))
                if found:
                    return found.group(1)
        await asyncio.sleep(0.5)
    raise SystemExit(f"no verification email for {email} in {log}")


async def _enrol(client: httpx.AsyncClient, body: dict[str, Any]) -> dict[str, Any]:
    if body.get("next_step") != "enrol":
        raise SystemExit(f"expected an authenticator enrolment, got {body}")
    token = body["challenge_token"]
    setup = (
        await client.post("/api/v1/auth/mfa/enrolment", json={"challenge_token": token})
    ).json()
    raw = str(setup["secret"])
    secret = base64.b32decode(raw + "=" * (-len(raw) % 8))
    code = totp.code_at(secret, totp.time_step(datetime.now(UTC)))
    done = await client.post(
        "/api/v1/auth/mfa/enrolment/confirm", json={"challenge_token": token, "code": code}
    )
    done.raise_for_status()
    session: dict[str, Any] = done.json()["session"]
    return session


async def _happy_path(client: httpx.AsyncClient, auth: dict[str, str]) -> list[str]:
    """A few of this redesign's settings and records, each of which must succeed."""
    steps: list[tuple[str, str, dict[str, Any] | None]] = [
        ("PATCH", "/api/v1/people/admission-settings", {"prefix": "SMK", "next_sequence": 41}),
        ("POST", "/api/v1/people/students", {"full_name": "Smoke Student"}),
        ("PATCH", "/api/v1/privacy/retention", {"read_notification_days": 90}),
        ("PATCH", "/api/v1/attendance/register-settings", {"registers_per_day": 2}),
        ("PATCH", "/api/v1/finance/discount-rules", {"second_child_bp": 1000}),
        (
            "POST",
            "/api/v1/finance/instalment-plans",
            {
                "name": "60/40 by mid-term",
                "parts": [
                    {"share_bp": 6000, "days_after_start": 0},
                    {"share_bp": 4000, "days_after_start": 42},
                ],
            },
        ),
        ("GET", "/api/v1/external-exams/bodies", None),
        ("GET", "/api/v1/grade-levels", None),
    ]
    failures = []
    for method, url, body in steps:
        resp = await client.request(method, url, json=body, headers=auth)
        if resp.status_code >= 300:
            failures.append(f"{method} {url} -> {resp.status_code} {resp.text[:200]}")
        elif url.endswith("/students"):
            number = resp.json()["student"]["admission_no"]
            if not str(number).startswith("SMK/") or not str(number).endswith("/0041"):
                failures.append(f"{method} {url} -> admission number {number}")
    print(f"happy path: {len(steps) - len(failures)} of {len(steps)} steps succeeded")
    return failures


def _value(schema: dict[str, Any], name: str, slug: str) -> str:
    if name == "slug":
        return slug
    schema = schema.get("anyOf", [schema])[0] if "anyOf" in schema else schema
    if "enum" in schema:
        return str(schema["enum"][0])
    fmt, kind = schema.get("format"), schema.get("type")
    if fmt == "uuid":
        return str(uuid4())
    if fmt == "date":
        return date.today().isoformat()
    if fmt == "date-time":
        return datetime.now(UTC).isoformat()
    if kind in ("integer", "number"):
        return str(schema.get("minimum", 1))
    if kind == "boolean":
        return "false"
    return "x"


def _resolve(spec: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
    ref = schema.get("$ref")
    if not ref:
        return schema
    node: Any = spec
    for part in ref.lstrip("#/").split("/"):
        node = node[part]
    return dict(node)


async def run(base_url: str, mail_log: Path, slug: str) -> int:
    email = f"director@{slug}.ng"
    async with httpx.AsyncClient(base_url=base_url, timeout=60) as client:
        made = await client.post(
            "/api/v1/schools",
            json={
                "school_name": f"{slug.title()} Academy",
                "slug": slug,
                "levels": LEVELS,
                "admin_full_name": "Ngozi Eze",
                "admin_email": email,
                "admin_password": PASSWORD,
            },
        )
        if made.status_code != 201:
            raise SystemExit(f"registration failed: {made.status_code} {made.text}")
        code = await _code_from_log(mail_log, email)
        verified = await client.post(
            f"/api/v1/schools/{slug}/verify", json={"email": email, "code": code}
        )
        verified.raise_for_status()
        session = await _enrol(client, verified.json())
        auth = {"Authorization": f"Bearer {session['access_token']}"}
        print(f"school {slug} registered and signed in")

        failures: list[str] = await _happy_path(client, auth)

        spec = (await client.get("/openapi.json")).json()
        statuses: Counter[int] = Counter()
        skipped: list[str] = []
        calls = 0
        for path, operations in spec["paths"].items():
            for method, op in operations.items():
                label = f"{method.upper()} {path}"
                if SKIP.search(path):
                    skipped.append(label)
                    continue
                url, query = path, {}
                for param in op.get("parameters", []):
                    schema = _resolve(spec, param.get("schema", {}))
                    value = _value(schema, param["name"], slug)
                    if param["in"] == "path":
                        url = url.replace("{" + param["name"] + "}", value)
                    elif param["in"] == "query" and param.get("required"):
                        query[param["name"]] = value
                body: dict[str, Any] | None = {} if method in ("post", "put", "patch") else None
                resp = await client.request(method, url, params=query, json=body, headers=auth)
                calls += 1
                statuses[resp.status_code] += 1
                if resp.status_code >= 500:
                    failures.append(f"{label} -> {resp.status_code} {resp.text[:200]}")
                elif resp.status_code >= 400 and "json" in resp.headers.get("content-type", ""):
                    problem = resp.json()
                    if not isinstance(problem, dict) or "code" not in problem:
                        failures.append(f"{label} -> {resp.status_code} without a code")
                if resp.status_code == 401 and not path.startswith(
                    ("/api/v1/platform", "/api/v1/webhooks")
                ):
                    failures.append(f"{label} -> 401: the director's session stopped working")
        print(f"{calls} calls, {len(skipped)} skipped: " + ", ".join(sorted(skipped)))
        print("statuses: " + ", ".join(f"{k}: {v}" for k, v in sorted(statuses.items())))
        for line in failures:
            print("FAIL " + line)
        return 1 if failures else 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument("--mail-log", type=Path, required=True)
    parser.add_argument("--slug", default=f"smoke{int(time.time())}")
    args = parser.parse_args()
    sys.exit(asyncio.run(run(args.base_url, args.mail_log, args.slug)))


if __name__ == "__main__":
    main()
