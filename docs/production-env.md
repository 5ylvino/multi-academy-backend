# Production environment checklist

Every value the API needs before it serves real schools. Derived from
`app/infrastructure/config/settings.py`; the full commented list is in [.env.example](../.env.example). How to get
each outside service's keys is in [external-services/](./external-services/README.md), one guide per service.

**Refuses to start** means the API exits at boot with `Unsafe production settings: ...` when the
value is missing or unsafe. These checks run when `MASMS_ENVIRONMENT` is `production` or
`staging`. Store every secret in the host's secret manager, never in git.

## Required

| Variable | Refuses to start | What it is |
| --- | --- | --- |
| `MASMS_ENVIRONMENT=production` | | Turns the safety checks below on |
| `MASMS_DATABASE_URL` | | School requests, user `masms_app` (not a superuser, so row-level security applies) |
| `MASMS_CONSOLE_DATABASE_URL` | yes, also if equal to the app URL | Owner console and platform jobs, user `masms_console` |
| `MASMS_MIGRATION_DATABASE_URL` | | Only for `alembic upgrade head`, user `masms_owner`; use the direct (unpooled) connection |
| `MASMS_REDIS_URL` | | Rate limits, caches, locks (use `rediss://` with TLS where offered) |
| `MASMS_JWT_PRIVATE_KEY_PEM` | yes | Ed25519 key that signs sign-in tokens |
| `MASMS_SECRET_PEPPER` | yes, if under 32 characters or the dev default | HMAC key for refresh tokens and codes |
| `MASMS_DATA_KEYS` and `MASMS_DATA_KEY_ID` | yes, if the id is not in the keys | AES-256-GCM keys for stored secrets (MFA seeds, school payment keys) |
| `MASMS_TRUSTED_HOSTS` | yes, if `*` | The API's host names, e.g. `["api.mas.ng"]` |
| `MASMS_TRUSTED_PROXY_HOPS` | | Number of proxies in front of the API (load balancer, CDN), so rate limits see real client IPs |
| `MASMS_PUBLIC_API_URL` | yes, if not `https://` | Public API address; payment webhooks are sent here |
| `MASMS_SCHOOL_APP_URL` | | e.g. `https://app.mas.ng`; links in invites and resets, and the canonical addresses and structured data of the school app's public pages |
| `MASMS_CONSOLE_APP_URL` | | e.g. `https://console.mas.ng`; console reset and enquiry links |
| `MASMS_EMAIL_PROVIDER=smtp` | yes, if `log` | Real email delivery |
| `MASMS_SMTP_HOST`, `MASMS_SMTP_PORT`, `MASMS_SMTP_USERNAME`, `MASMS_SMTP_PASSWORD` | host required for smtp | Mail server login (`MASMS_SMTP_STARTTLS=true` by default) |
| `MASMS_EMAIL_FROM_ADDRESS`, `MASMS_EMAIL_FROM_NAME` | | Sender shown on emails (defaults `no-reply@mas.ng`, `MA-SMS`) |
| `MASMS_OBJECT_STORE=s3` | yes, if `local` | Private files in Neon Object Storage or any S3-compatible store |
| `AWS_ENDPOINT_URL_S3`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` (or the `MASMS_OBJECT_STORE_*` names) | yes | Storage endpoint and keys; also set `AWS_REGION` and `MASMS_OBJECT_STORE_BUCKET` |
| `MASMS_PAYMENTS_ALLOW_TEST_KEYS=false` | yes, if true | Schools can't connect Paystack test keys |
| Platform billing: `MASMS_PLATFORM_PAYSTACK_PUBLIC_KEY` + `MASMS_PLATFORM_PAYSTACK_SECRET_KEY`, or `MASMS_PLATFORM_BANK_TRANSFER_DETAILS` (or both) | yes, if neither; both keys or neither; secret must be live (`sk_live_`) | How schools pay for their plan |

Database URLs can be pasted as the host gives them (e.g. Neon's
`postgresql://...?sslmode=require&channel_binding=require`): the API converts them to
`postgresql+asyncpg://...?ssl=require`, which keeps TLS on.

`MASMS_PLATFORM_MFA_REQUIRED` must stay `true` (the default); the API refuses to start if it is off.

## Recommended

| Variable | What it is |
| --- | --- |
| `MASMS_SALES_INBOX_EMAIL` | Where "Book a demo" and contact requests are emailed; empty means console only |
| `MASMS_LOG_JSON=true`, `MASMS_LOG_LEVEL=INFO` | Structured logs for log shipping (JSON is the default) |
| `MASMS_DATABASE_PGBOUNCER=true` | When the app and console URLs go through PgBouncer or Neon's pooled endpoint |
| `MASMS_DOCS_ENABLED=false` | Hide `/docs` publicly if you prefer |
| `MASMS_METRICS_ENABLED` | Prometheus `/metrics`; keep it reachable only from monitoring |

## Optional features

| Variable | What it is |
| --- | --- |
| `MASMS_AI_TUTOR_PROVIDER=anthropic` + `MASMS_ANTHROPIC_API_KEY` | AI tutor; `none` keeps it off |
| `MASMS_VIDEO_SEARCH_PROVIDER=youtube` + `MASMS_YOUTUBE_API_KEY` | Video picks for the tutor |
| `MASMS_APP_UPDATES_CERTIFICATE_PEM` + `MASMS_APP_UPDATES_PUBLISH_TOKEN` | Over-the-air mobile app updates published by the mobile repo's CI ([app-updates.md](app-updates.md)) |
| `MASMS_DATABASE_READ_URL` | Read replica for reports |
| `MASMS_JWT_PREVIOUS_PUBLIC_KEYS` | Old public keys during a signing-key rotation |
| `MASMS_PAYMENT_CALLBACK_URL`, `MASMS_PLATFORM_PAY_PAGE_URL` | Override the default return and pay pages |

## Generating secrets

```bash
# MASMS_JWT_PRIVATE_KEY_PEM: prints one .env-ready line (a multi-line PEM, a \n-escaped one
# or base64 of the PEM are all accepted, so paste whichever form your secret store prefers)
uv run python -m app.presentation.cli generate-jwt-key
# MASMS_SECRET_PEPPER
python3 -c "import secrets;print(secrets.token_urlsafe(48))"
# One data key; set MASMS_DATA_KEYS={"d1":"<key>"} and MASMS_DATA_KEY_ID=d1
python3 -c "import base64,secrets;print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip('='))"
```

Never change the pepper or remove a data key once real data exists: refresh tokens and stored
secrets depend on them. To rotate a data key, add a new id, point `MASMS_DATA_KEY_ID` at it and
keep the old one.

## Database users

Create them once per database with [deploy/postgres/init.sql](../deploy/postgres/init.sql), with
strong passwords instead of the local `app`, `console` and `owner`. All three URLs point at the
same database with different users.
