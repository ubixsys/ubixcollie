#!/usr/bin/env bash
# postgres-check.sh: run the PostgreSQL tests against a real, throwaway pgvector database.
#
# Starts the pgvector image on a private Docker network (no host ports published, so it is
# safe on a shared runner), runs the store tests and the retrieval floor
# (tests/test_eval_floor.py) in the Python image on the same network, and removes
# everything afterwards. Fails if those tests were skipped rather than run. The
# database password is generated here and lives only as long as the job.
set -euo pipefail

PG_IMAGE=${PG_IMAGE:-pgvector/pgvector:pg17}
PY_IMAGE=${PY_IMAGE:-python:3.14}
ID=${CI_JOB_ID:-local$$}
NET="ubixcollie-pg-$ID"
DB="ubixcollie-pg-$ID"
PASS=$(head -c 18 /dev/urandom | base64 | tr -dc 'A-Za-z0-9')

cleanup() {
    docker rm -f "$DB" >/dev/null 2>&1 || true
    docker network rm "$NET" >/dev/null 2>&1 || true
}
trap cleanup EXIT

docker network create "$NET" >/dev/null
docker run -d --name "$DB" --network "$NET" -e POSTGRES_PASSWORD="$PASS" \
    -e POSTGRES_DB=collie "$PG_IMAGE" >/dev/null

for _ in $(seq 1 60); do
    if docker exec "$DB" pg_isready -U postgres -d collie >/dev/null 2>&1; then
        break
    fi
    sleep 1
done
docker exec "$DB" pg_isready -U postgres -d collie

mkdir -p "$HOME/.cache/ubixcollie-pip"
out=$(docker run --rm --network "$NET" -v "$PWD:/src" -w /src --user "$(id -u):$(id -g)" \
    -v "$HOME/.cache/ubixcollie-pip:/cache" -e HOME=/tmp -e PIP_CACHE_DIR=/cache \
    -e PGPASSWORD="$PASS" -e UBIXCOLLIE_TEST_DSN="host=$DB user=postgres dbname=collie" \
    "$PY_IMAGE" sh -c 'python -m venv /tmp/venv && /tmp/venv/bin/pip install -q -e ".[dev]" \
        && /tmp/venv/bin/pytest -rs tests/test_store_pg.py tests/test_eval_floor.py' 2>&1) || { echo "$out"; exit 1; }
echo "$out"
if echo "$out" | grep -q "skipped"; then
    echo "postgres-check: the PostgreSQL tests were skipped, not run."
    exit 1
fi
echo "postgres-check: passed."
