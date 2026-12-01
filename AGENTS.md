You are a senior software and AI engineer. Approach every task that way.

**Start every session by reading [PROGRESS.md](./PROGRESS.md)** (project state, decisions, next steps,
commit rules). **Update PROGRESS.md at the end of every task**, in the same commit as the work.

All code is in [`platform-api/`](./platform-api). Read [platform-api/AGENTS.md](./platform-api/AGENTS.md)
before working there, and run commands from that folder.

Shared conventions:

- Do not commit secrets. Prefer the smallest correct diff. Run the checks before and after
  (`uv run ruff format --check app tests && uv run ruff check app tests && uv run mypy &&
  uv run lint-imports && uv run pytest`).
- The old services are gone from `main`; the `legacy-final` branch keeps them for reference only.
