# load-test

[Locust](https://locust.io/) load test for the Tracking-Parking API
(`services/api`), simulating concurrent traffic from all four kinds of real
client this system has: the edge-device fleet (heartbeats, entry/exit
events, command acks), the public viewer (`services/web`, read-only
polling), the manager console (`services/manager`, count adjustments), and
the admin console (`services/admin-web`, full CRUD + auth lifecycle). See
`locustfile.py` for the traffic mix and weighting.

Runs against its own standalone `db` + `api` stack
(`docker-compose.load.yml`), namespaced (`trapa-load-*`, ports
23306/28000) so it can run alongside the normal dev stack and
`services/e2e`'s stack without conflicting. Frontends aren't part of this
stack on purpose — a load test's job here is finding out how the API holds
up under concurrency, not benchmarking Vite's dev server.

Backend code coverage is collected the same way `services/e2e` does (via
`coverage.py` wrapping the `api` container's `uvicorn` process, flushed on
container stop) and reported after each run — see
[Interpreting results](#interpreting-results) for why it's informational
here rather than a gate.

## Quick start

```bash
cd services/load-test
bash scripts/run-load-test.sh
```

This builds and starts the stack, seeds fixture data (parking lots +
devices, plus an admin allow-list entry), runs Locust headless for 3
minutes against it, flushes + reports backend coverage, tears the stack
down, and prints a consolidated summary (request stats + coverage).
Reports are left behind for later inspection:

- `load-test-report/report.html` — Locust's own charts (RPS, response
  times, failures over time)
- `load-test-report/results_*.csv` — raw stats/failures/exceptions
- `coverage-backend/html/index.html` — line-by-line backend coverage

### Tuning load

```bash
LOCUST_USERS=200 LOCUST_SPAWN_RATE=20 LOCUST_RUN_TIME=10m bash scripts/run-load-test.sh
```

| Env var | Default | Meaning |
|---|---|---|
| `LOCUST_USERS` | `60` | Total concurrent simulated users across all four classes |
| `LOCUST_SPAWN_RATE` | `5` | Users started per second when ramping up |
| `LOCUST_RUN_TIME` | `3m` | How long to sustain load once fully ramped |

By default the four classes share `LOCUST_USERS` proportionally by
`weight` (a generic traffic-mix approximation). To instead model a
specific real headcount (e.g. "6 manager tabs, 1 admin, 10 public
viewers"), pin each class to an exact count — 0 (the default) means "not
fixed, use weight" as before. When every class is pinned, set
`LOCUST_USERS` to their sum so there's no unassigned remainder:

| Env var | Default | Class |
|---|---|---|
| `LOCUST_DEVICE_COUNT` | `0` | `DeviceUser` |
| `LOCUST_VIEWER_COUNT` | `0` | `PublicViewerUser` |
| `LOCUST_MANAGER_COUNT` | `0` | `ManagerUser` |
| `LOCUST_ADMIN_COUNT` | `0` | `AdminConsoleUser` |

```bash
SEED_PARKING_LOT_COUNT=7 SEED_DEVICE_COUNT=1 SEED_GENERAL_USER_COUNT=6 \
LOCUST_DEVICE_COUNT=1 LOCUST_VIEWER_COUNT=10 LOCUST_MANAGER_COUNT=6 LOCUST_ADMIN_COUNT=1 \
LOCUST_USERS=18 LOCUST_SPAWN_RATE=18 \
bash scripts/run-load-test.sh
```

### Interactive mode

To drive the load manually and watch it live (Locust's web UI), start the
stack and seed it yourself, then run Locust without `--headless`:

```bash
bash scripts/stack-up.sh
# once: python3.12 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
# (prefer python3.12 specifically if your `python3` resolves to a Python
# whose ensurepip/pyexpat is broken — scripts/run-load-test.sh picks a
# working interpreter automatically; see its comments)
source .venv/bin/activate
python scripts/seed.py
locust -f locustfile.py --host http://localhost:28000
# open http://localhost:8089, set user count / spawn rate, Start
# when done:
bash scripts/stack-down.sh
```

## How it's built

- **`docker-compose.load.yml`** — standalone `db` + `api`, `api` run under
  `coverage run --branch` instead of plain `uvicorn` (no `--reload`: a
  reloading subprocess would fragment coverage.py's data file, and reload's
  file-watching overhead would skew latency numbers anyway).
- **`scripts/seed.py`** — logs in as a seeded admin (test-mode Google
  credential, same trick as `services/e2e`), creates parking lots +
  devices through the real API, and writes `seed-data.json` for
  `locustfile.py` to read. Configurable via `SEED_PARKING_LOT_COUNT` /
  `SEED_DEVICES_PER_LOT` / `SEED_GENERAL_USER_COUNT` (defaults: 10 lots × 3
  devices = 30 devices, 10 manager-console users). `SEED_DEVICE_COUNT`
  overrides `SEED_DEVICES_PER_LOT` with an exact total instead, placed
  round-robin starting from lot 0 — for an uneven real layout (e.g. only
  one of several lots actually has hardware installed).
- **`locustfile.py`** — four `HttpUser` classes (`DeviceUser`,
  `PublicViewerUser`, `ManagerUser`, `AdminConsoleUser`), weighted so the
  simulated traffic mix roughly matches reality (many devices, moderate
  viewer polling, fewer manager/admin sessions). Each class spends a small
  slice of its tasks on requests *expected* to fail (bad API key, wrong
  email format, deleting a parking lot that still has a device, ...) so
  those error-handling branches run under load too, not just the happy
  path — each such task uses Locust's `catch_response` to mark the expected
  status as a success, so it doesn't show up as a real failure in the
  report.
- **`scripts/report.py`** — prints backend coverage (statements/branches)
  plus Locust's request-stats table. Exits non-zero if there were
  *unexpected* request failures or either report is missing.

## Interpreting results

- **The DB connection pool and keep-alive timeout were real, found-by-this-suite
  bottlenecks — now fixed in `services/api`.** An 80-user validation run
  produced one `RemoteDisconnected` on `GET /parking-lots`: `uvicorn`'s
  default 5s keep-alive timeout raced against clients whose next request
  landed just after the server had already closed an idle persistent
  connection (routine at that concurrency, since several `HttpUser` classes
  have `wait_time` upper bounds at or past 5s). `services/api` now sets
  `--timeout-keep-alive 30` (see its `Dockerfile` and this suite's
  `docker-compose.load.yml`) and makes its SQLAlchemy pool explicit and
  larger — `db_pool_size`/`db_max_overflow` in `app/config.py`, previously
  an implicit default of 5 + 10 overflow = 15 max behind a single `uvicorn`
  worker, now 10 + 20 = 30 and tunable via env vars without a code change.
  This load test still deliberately runs a single worker process, same as
  the dev/E2E stacks (see the comment in `docker-compose.load.yml`) — if a
  future run's bottleneck turns out to be CPU-bound single-process
  throughput rather than connection handling, that's a bigger topology
  change (multi-worker `uvicorn`) outside this suite's scope.
- **Coverage here is informational, not a gate.** Unlike `services/e2e`
  (which fails below 100%), a load test's pass/fail signal is request
  failures — coverage is a side effect of running realistic traffic, useful
  for spotting whole endpoints or branches this suite doesn't touch, but
  100% isn't the goal (that's what `services/e2e` and `services/api/tests`
  are for). A default run typically lands around 99% statements / ~90%
  branches; the remaining gaps are specific, known, and not worth chasing
  further through this suite:
  - `app/google_auth.py`'s real `google_id_token.verify_oauth2_token(...)`
    call — only reached when `GOOGLE_AUTH_TEST_MODE` is off, which this
    stack never runs with (a real Google network round-trip can't be
    scripted end-to-end anyway).
  - `app/google_auth.py`'s `label_from_email` format-mismatch `ValueError`
    — defensive code for an email that already passed
    `verify_google_id_token`'s own format check earlier in every real call
    path; unreachable without calling the function directly, which nothing
    in this suite (or the API) does.
  - `app/main.py`'s `UnhandledExceptionMiddleware` catch-all — by design
    only reached by a genuine unhandled exception (a raw DB error, say);
    every path this suite's tasks can construct through valid JSON either
    succeeds or hits one of the app's own `DomainError` subclasses instead.
  - `app/routers/health.py`'s DB-down branch — would require breaking the
    DB connection mid-request, which isn't something a load test should do
    to itself mid-run.
  - `app/usecases/admin_user_usecase.py`'s "can't delete the last admin"
    guard — reachable in principle, but only by temporarily leaving the
    seed admin unable to log in, which would spuriously fail every *other*
    concurrent `AdminConsoleUser`'s login for the rest of the run. Not
    worth the collateral damage in a suite where many virtual users share
    one database.
  - `app/usecases/auth_usecase.py`'s "user not found" branch in `refresh`
    (record exists, owning user doesn't) — turned out to be dead code:
    `admin_refresh_tokens.user_id` is `ON DELETE CASCADE`
    (`app/models/admin_refresh_token.py`), so deleting a user deletes their
    refresh token row with it. `locustfile.py`'s
    `refresh_after_user_deleted` task exists specifically to keep proving
    this — if that cascade were ever removed, the task would start
    reproducing an orphaned-token 500 instead of a clean 401.
