#!/usr/bin/env bash
# Starts the standalone load-test stack (services/load-test/docker-compose.load.yml)
# and blocks until the API is actually answering HTTP requests — mirrors
# services/e2e/scripts/stack-up.sh.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

COMPOSE="docker compose -f docker-compose.load.yml"

echo "==> Building and starting the load-test stack..."
$COMPOSE up -d --build

wait_for_http() {
  local url="$1" name="$2"
  echo "==> Waiting for $name ($url)..."
  for _ in $(seq 1 90); do
    if curl -sf -o /dev/null "$url"; then
      echo "==> $name is up."
      return 0
    fi
    sleep 2
  done
  echo "!! Timed out waiting for $name at $url" >&2
  $COMPOSE logs --tail 100
  exit 1
}

wait_for_http "http://localhost:28000/api/v1/health" "api"

echo "==> Seeding the load-test admin allow-list..."
$COMPOSE exec -T -e PYTHONPATH=. api python scripts/manage_admin_allowlist.py add 88.l.loadtest.nutfes@gmail.com

echo "==> Load-test stack ready."
