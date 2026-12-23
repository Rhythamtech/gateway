#!/bin/sh
set -eu
cd "$(dirname "$0")"

git pull --ff-only

set -- -f docker-compose.yml -f docker-compose-cf.yml
docker compose "$@" build
docker compose "$@" run --rm --no-deps api alembic upgrade head
exec docker compose "$@" up -d
