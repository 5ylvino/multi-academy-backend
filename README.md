# Multi-Academy backend

The API for MA-SMS (Multi-Academy School Management System): one FastAPI server in
[`platform-api/`](./platform-api), built in clean architecture with PostgreSQL row-level security
for tenant isolation, Redis, and an outbox worker.

Everything lives in `platform-api/`. Run every command from that folder:

```bash
cd platform-api
uv sync
cp .env.example .env
docker compose up -d postgres redis
uv run alembic upgrade head
uv run python -m app.presentation.http             # API on :8000, docs at /docs
uv run python -m app.presentation.workers.outbox   # second terminal: background jobs and emails
```

Full guide (architecture, database roles, process roles, checks, endpoints):
[platform-api/README.md](./platform-api/README.md). Every setting is documented in
[platform-api/.env.example](./platform-api/.env.example).

- CI: [.github/workflows/ci.yml](./.github/workflows/ci.yml) runs lint, types, layer rules, tests
  and the Docker build on every pull request.
- Project state, decisions and next steps: [PROGRESS.md](./PROGRESS.md).
- The old services (NestJS `web-server` and six FastAPI services) were removed on 1 Dec 2026.
  Their last version is on the `legacy-final` branch.

Never commit `.env` files or credentials.
