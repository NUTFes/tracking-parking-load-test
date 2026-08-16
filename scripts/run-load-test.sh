#!/usr/bin/env bash
# Full pipeline: start the load-test stack, seed fixture data, run Locust
# headless against it, flush + report backend coverage, tear the stack
# down, then print a consolidated summary. Mirrors services/e2e/scripts/run-e2e.sh's
# "always clean up and report, even on failure" structure.
#
# Tunable via env vars:
#   LOCUST_USERS        total concurrent simulated users (default 60)
#   LOCUST_SPAWN_RATE    users started per second (default 5)
#   LOCUST_RUN_TIME      how long to sustain load, e.g. 3m/10m (default 3m)
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

LOCUST_USERS="${LOCUST_USERS:-60}"
LOCUST_SPAWN_RATE="${LOCUST_SPAWN_RATE:-5}"
LOCUST_RUN_TIME="${LOCUST_RUN_TIME:-3m}"
export LOAD_API_URL="${LOAD_API_URL:-http://localhost:28000}"

if [ ! -d .venv ]; then
  # Prefer python3.12 (what services/api itself targets) when available.
  # Plain `python3` can point at a Python whose ensurepip/pyexpat is broken
  # by a mismatched system libexpat (seen with some Homebrew python@3.14
  # installs) — pick the first interpreter that actually works.
  PYTHON_BIN=""
  for candidate in python3.12 python3.13 python3.11 python3; do
    if command -v "$candidate" >/dev/null 2>&1; then
      PYTHON_BIN="$candidate"
      break
    fi
  done
  echo "==> Creating Python venv with $PYTHON_BIN..."
  "$PYTHON_BIN" -m venv .venv
fi
source .venv/bin/activate
pip install --quiet -r requirements.txt

bash scripts/stack-up.sh
UP_STATUS=$?
if [ "$UP_STATUS" -ne 0 ]; then
  echo "!! Stack failed to start; aborting." >&2
  exit "$UP_STATUS"
fi

echo "==> Seeding fixture data..."
python scripts/seed.py
SEED_STATUS=$?

LOCUST_STATUS=0
if [ "$SEED_STATUS" -eq 0 ]; then
  echo "==> Running Locust (users=$LOCUST_USERS, spawn-rate=$LOCUST_SPAWN_RATE, run-time=$LOCUST_RUN_TIME)..."
  rm -rf load-test-report && mkdir -p load-test-report
  locust -f locustfile.py --headless \
    --users "$LOCUST_USERS" --spawn-rate "$LOCUST_SPAWN_RATE" --run-time "$LOCUST_RUN_TIME" \
    --host "$LOAD_API_URL" \
    --csv=load-test-report/results --csv-full-history \
    --html=load-test-report/report.html
  LOCUST_STATUS=$?
else
  echo "!! Seeding failed; skipping the Locust run." >&2
fi

bash scripts/stack-down.sh
DOWN_STATUS=$?

python scripts/report.py
REPORT_STATUS=$?

if [ "$SEED_STATUS" -ne 0 ]; then
  echo "!! Seeding failed (exit $SEED_STATUS)." >&2
fi
if [ "$LOCUST_STATUS" -ne 0 ]; then
  echo "!! Locust reported errors (exit $LOCUST_STATUS) — see load-test-report/report.html." >&2
fi
if [ "$DOWN_STATUS" -ne 0 ]; then
  echo "!! Stack teardown / backend coverage export had errors (exit $DOWN_STATUS)." >&2
fi

exit $(( SEED_STATUS != 0 || LOCUST_STATUS != 0 || DOWN_STATUS != 0 || REPORT_STATUS != 0 ))
