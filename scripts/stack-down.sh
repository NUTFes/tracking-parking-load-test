#!/usr/bin/env bash
# Flushes backend coverage (coverage.py only saves its data file on a clean
# process exit, so the api container must be stopped — not killed — before
# the data can be read), generates the backend coverage report, then tears
# the whole load-test stack down. Mirrors services/e2e/scripts/stack-down.sh.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

COMPOSE="docker compose -f docker-compose.load.yml"

echo "==> Stopping api container to flush coverage.py's data file..."
$COMPOSE stop api

echo "==> Generating backend coverage report..."
$COMPOSE run --rm --no-deps api sh -c '
  set -e
  coverage report --data-file=coverage-backend/.coverage.load --skip-empty
  coverage json --data-file=coverage-backend/.coverage.load -o coverage-backend/coverage.json
  coverage html --data-file=coverage-backend/.coverage.load -d coverage-backend/html
'

echo "==> Tearing down the load-test stack..."
$COMPOSE down -v

echo "==> Done. Backend coverage report: services/load-test/coverage-backend/"
