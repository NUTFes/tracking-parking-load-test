#!/usr/bin/env bash
# Capacity/step-load test: holds device/manager/admin traffic at a
# realistic fixed headcount and ramps services/web's public-viewer traffic
# up in stages to find where it starts degrading. Unlike run-load-test.sh's
# single fixed level, this drives locustfile.py's StepViewerLoadShape
# (a Locust LoadTestShape), which controls user count/timing itself — so
# --users/--spawn-rate/--run-time are NOT passed to locust here, and
# request failures at the top of the ramp are an *expected*, desired
# finding, not a bug — --exit-code-on-error 0 reflects that (a nonzero
# exit here means the harness itself broke, not that the system's limit
# was reached).
#
# Tunable via env vars:
#   LOCUST_DEVICE_COUNT         fixed device count (default 1)
#   LOCUST_MANAGER_COUNT        fixed manager count (default 6)
#   LOCUST_ADMIN_COUNT          fixed admin count (default 1)
#   LOCUST_STEP_VIEWER_COUNTS   comma-separated viewer counts per stage
#                               (default 10,25,50,100,200,400,800)
#   LOCUST_STEP_STAGE_SECONDS   seconds held at each stage (default 60)
#   LOCUST_STEP_SPAWN_RATE      users/sec while ramping between stages (default 20)
#   SEED_PARKING_LOT_COUNT / SEED_DEVICE_COUNT / SEED_GENERAL_USER_COUNT
#                               same meaning as run-load-test.sh
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

export LOAD_API_URL="${LOAD_API_URL:-http://localhost:28000}"
export LOCUST_STEP_LOAD=true
export LOCUST_DEVICE_COUNT="${LOCUST_DEVICE_COUNT:-1}"
export LOCUST_MANAGER_COUNT="${LOCUST_MANAGER_COUNT:-6}"
export LOCUST_ADMIN_COUNT="${LOCUST_ADMIN_COUNT:-1}"
export LOCUST_STEP_VIEWER_COUNTS="${LOCUST_STEP_VIEWER_COUNTS:-10,25,50,100,200,400,800}"
export LOCUST_STEP_STAGE_SECONDS="${LOCUST_STEP_STAGE_SECONDS:-60}"
export LOCUST_STEP_SPAWN_RATE="${LOCUST_STEP_SPAWN_RATE:-20}"
export SEED_PARKING_LOT_COUNT="${SEED_PARKING_LOT_COUNT:-7}"
export SEED_DEVICE_COUNT="${SEED_DEVICE_COUNT:-1}"
export SEED_GENERAL_USER_COUNT="${SEED_GENERAL_USER_COUNT:-$LOCUST_MANAGER_COUNT}"
# Deliberately unset: PublicViewerUser must stay weight-based (fixed_count=0)
# so it's the one class that absorbs the shape's growing target.
unset LOCUST_VIEWER_COUNT

if [ ! -d .venv ]; then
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

echo "==> Seeding fixture data (7 lots / 1 device / ${LOCUST_MANAGER_COUNT} manager identities)..."
python scripts/seed.py
SEED_STATUS=$?

LOCUST_STATUS=0
if [ "$SEED_STATUS" -eq 0 ]; then
  STAGE_COUNT=$(( $(echo "$LOCUST_STEP_VIEWER_COUNTS" | tr -cd ',' | wc -c) + 1 ))
  TOTAL_SECONDS=$(( STAGE_COUNT * LOCUST_STEP_STAGE_SECONDS ))
  echo "==> Running step-load shape: viewers ${LOCUST_STEP_VIEWER_COUNTS} (${STAGE_COUNT} stages x ${LOCUST_STEP_STAGE_SECONDS}s = ~${TOTAL_SECONDS}s), device=${LOCUST_DEVICE_COUNT} manager=${LOCUST_MANAGER_COUNT} admin=${LOCUST_ADMIN_COUNT} fixed..."
  rm -rf load-test-report && mkdir -p load-test-report
  locust -f locustfile.py --headless \
    --host "$LOAD_API_URL" \
    --exit-code-on-error 0 \
    --csv=load-test-report/results --csv-full-history \
    --html=load-test-report/report.html
  LOCUST_STATUS=$?
else
  echo "!! Seeding failed; skipping the Locust run." >&2
fi

bash scripts/stack-down.sh
DOWN_STATUS=$?

python scripts/report_steps.py
REPORT_STATUS=$?

if [ "$SEED_STATUS" -ne 0 ]; then
  echo "!! Seeding failed (exit $SEED_STATUS)." >&2
fi
if [ "$LOCUST_STATUS" -ne 0 ]; then
  echo "!! Locust itself errored (exit $LOCUST_STATUS, not just request failures) — see load-test-report/report.html." >&2
fi
if [ "$DOWN_STATUS" -ne 0 ]; then
  echo "!! Stack teardown / backend coverage export had errors (exit $DOWN_STATUS)." >&2
fi

exit $(( SEED_STATUS != 0 || LOCUST_STATUS != 0 || DOWN_STATUS != 0 || REPORT_STATUS != 0 ))
