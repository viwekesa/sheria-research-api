#!/usr/bin/env bash
# Run the test suite against the compose Postgres WITHOUT publishing any database port.
#
# The tests run in a throwaway container that shares the database container's network
# namespace, so the database is reachable as localhost:5432 from inside it only. Use this
# where the host cannot reach the published port (e.g. Colima only tunnels 0.0.0.0 mappings).
# On Docker Desktop you can instead run `docker compose up -d db && uv run pytest`.
#
# The working tree is streamed into the container over stdin rather than bind-mounted:
# file-sharing mounts can serve a stale copy of a file edited a moment ago.
#
# Usage: scripts/test.sh [pytest args...]
set -euo pipefail
cd "$(dirname "$0")/.."

docker compose up -d --wait db

COPYFILE_DISABLE=1 tar --exclude=.venv --exclude=.git --exclude=.idea --exclude=__pycache__ \
    --exclude=.mypy_cache --exclude=.ruff_cache --exclude=.pytest_cache -cf - . |
  docker run --rm -i \
    --network container:sheria-research-db \
    -v sheria-uv-cache:/cache \
    -e UV_CACHE_DIR=/cache/uv \
    -e UV_PROJECT_ENVIRONMENT=/cache/venv \
    -e TEST_DATABASE_URL=postgresql+psycopg://sheria:sheria@localhost:5432/sheria_test \
    -e PYTHONDONTWRITEBYTECODE=1 \
    ghcr.io/astral-sh/uv:python3.12-bookworm-slim \
    sh -c '
      mkdir -p /work && tar -C /work -xf - && cd /work &&
      uv sync --frozen -q && uv run --frozen pytest -p no:cacheprovider "$@"
    ' sh "$@"
