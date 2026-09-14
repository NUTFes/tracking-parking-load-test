"""Load test for the Tracking-Parking API (services/api), run with Locust
against the standalone stack in docker-compose.load.yml.

Four User classes stand in for the four kinds of real traffic the API
receives, weighted roughly by how the real system is actually used — many
concurrent edge devices, a steady trickle of public-viewer polling, fewer
manager adjustments, fewer still admin-console operations:

  - DeviceUser         edge devices: heartbeat / entry+exit events / command ack
  - PublicViewerUser    services/web: unauthenticated read-only polling
  - ManagerUser         services/manager: signed-in count adjustments
  - AdminConsoleUser    services/admin-web: full CRUD + auth lifecycle

Every class also spends a small slice of its tasks on requests that are
*expected* to fail (bad API key, wrong email format, deleting a parking lot
that still has a device, ...) — under a pure happy-path load test those
branches (401/404/409 handling) would never execute, and this project treats
"how much of app/ ran" as a real signal (see services/e2e for the same idea
applied to correctness testing). Coverage here is informational, not a gate
— unlike e2e's pass/fail threshold, a load test's job is realistic traffic,
not exhaustive branch enumeration; see scripts/report.py and README.md.

Requires services/load-test/seed-data.json (scripts/seed.py) to already
exist — run via scripts/run-load-test.sh rather than invoking `locust`
directly unless you've seeded by hand.
"""
import itertools
import os
import random
import threading
import uuid

import requests
from locust import HttpUser, task, between

from locust_common import (
    API_URL,
    SEED_ADMIN_EMAIL,
    fake_google_credential,
    forge_admin_access_token,
    general_user_email,
    load_seed_data,
    now_iso,
)

_seed = load_seed_data()
_devices = _seed["devices"]
_parking_lots = _seed["parking_lots"]
_general_user_count = _seed["general_user_count"]

_device_cycle_lock = threading.Lock()
_device_cycle = itertools.cycle(_devices)

_general_user_index_lock = threading.Lock()
_general_user_index_cycle = itertools.cycle(range(_general_user_count))

# Exact headcount per class instead of weight-based ratios, for scenarios
# that model a specific real turnout (e.g. "6 manager tabs open, 1 admin, 10
# public viewers") rather than a generic traffic mix. 0 (the default) means
# "not fixed" — Locust falls back to that class's `weight` for its share of
# the remaining pool, unchanged from before these existed.
DEVICE_USER_FIXED_COUNT = int(os.environ.get("LOCUST_DEVICE_COUNT", "0"))
PUBLIC_VIEWER_FIXED_COUNT = int(os.environ.get("LOCUST_VIEWER_COUNT", "0"))
MANAGER_FIXED_COUNT = int(os.environ.get("LOCUST_MANAGER_COUNT", "0"))
ADMIN_CONSOLE_FIXED_COUNT = int(os.environ.get("LOCUST_ADMIN_COUNT", "0"))

COMMAND_TYPES = ["restart", "start_counting", "stop_counting"]


def _next_device() -> dict:
    with _device_cycle_lock:
        return next(_device_cycle)


def _next_general_user_index() -> int:
    with _general_user_index_lock:
        return next(_general_user_index_cycle)


def _random_lot() -> dict:
    return random.choice(_parking_lots)


def _random_device() -> dict:
    return random.choice(_devices)


# Lot ids that actually have a device — not necessarily every seeded lot:
# SEED_DEVICE_COUNT (services/load-test/scripts/seed.py) can place devices
# on only some of the seeded lots (e.g. a real deployment where just one of
# several physical spots has hardware installed), unlike the default
# every-lot-gets-some-devices seeding.
_lot_ids_with_devices = {d["parking_lot_id"] for d in _devices}
_lots_with_devices = [lot for lot in _parking_lots if lot["id"] in _lot_ids_with_devices]


def _random_lot_with_device() -> dict:
    return random.choice(_lots_with_devices)


def _expect_status(response, expected: int) -> None:
    if response.status_code == expected:
        response.success()
    else:
        response.failure(f"expected {expected}, got {response.status_code}: {response.text[:200]}")


class DeviceUser(HttpUser):
    """One simulated edge device. Assigned one fixed device (round-robin
    over the seeded pool in on_start) and reuses it for its whole lifetime —
    a real device never changes its own API key mid-run."""

    host = API_URL
    weight = 10
    fixed_count = DEVICE_USER_FIXED_COUNT
    wait_time = between(1, 3)

    def on_start(self):
        self.device = _next_device()
        self.headers = {"X-API-Key": self.device["api_key"]}

    @task(6)
    def heartbeat(self):
        with self.client.post(
            "/api/v1/heartbeat", json={"status": "ok"}, headers=self.headers,
            name="/api/v1/heartbeat", catch_response=True,
        ) as res:
            if not res.ok:
                res.failure(f"heartbeat failed: {res.status_code}")
                return
            res.success()
            for command in res.json().get("commands", []):
                self._ack(command["id"])

    def _ack(self, command_id: int) -> None:
        outcome = random.choices(["completed", "failed"], weights=[9, 1])[0]
        self.client.post(
            f"/api/v1/commands/{command_id}/ack",
            json={"status": outcome, "result_message": "load-test simulated failure" if outcome == "failed" else None},
            headers=self.headers,
            name="/api/v1/commands/[id]/ack",
        )

    @task(3)
    def entry_event(self):
        self.client.post(
            "/api/v1/events",
            json={"request_id": str(uuid.uuid4()), "event_type": "entry", "detected_at": now_iso()},
            headers=self.headers, name="/api/v1/events [entry]",
        )

    @task(2)
    def exit_event(self):
        self.client.post(
            "/api/v1/events",
            json={"request_id": str(uuid.uuid4()), "event_type": "exit", "detected_at": now_iso()},
            headers=self.headers, name="/api/v1/events [exit]",
        )

    @task(1)
    def heartbeat_with_invalid_key(self):
        """Exercises app/deps.py's get_current_device 401 branch — a device
        with a revoked or mistyped key."""
        with self.client.post(
            "/api/v1/heartbeat", json={"status": "ok"}, headers={"X-API-Key": "not-a-real-key"},
            name="/api/v1/heartbeat [invalid key]", catch_response=True,
        ) as res:
            _expect_status(res, 401)

    @task(1)
    def heartbeat_with_missing_key(self):
        """Distinct branch from an invalid key: no X-API-Key header at all
        (app/deps.py's "X-API-Key header is required" 401, separate from
        the "invalid API key" 401 above)."""
        with self.client.post(
            "/api/v1/heartbeat", json={"status": "ok"}, name="/api/v1/heartbeat [missing key]", catch_response=True,
        ) as res:
            _expect_status(res, 401)

    @task(1)
    def entry_event_tz_aware(self):
        """A device reporting in an explicit UTC offset instead of naive
        local time — exercises app/utils.py's to_naive_local conversion
        branch, which every other event in this suite (naive timestamps)
        skips entirely."""
        self.client.post(
            "/api/v1/events",
            json={"request_id": str(uuid.uuid4()), "event_type": "entry", "detected_at": now_iso() + "+09:00"},
            headers=self.headers, name="/api/v1/events [entry, tz-aware]",
        )

    @task(1)
    def ack_unknown_command(self):
        """Exercises HeartbeatUsecase.ack_command's 404 branch (command
        doesn't exist / belongs to another device)."""
        with self.client.post(
            "/api/v1/commands/999999999/ack", json={"status": "completed"}, headers=self.headers,
            name="/api/v1/commands/[id]/ack [missing]", catch_response=True,
        ) as res:
            _expect_status(res, 404)


class PublicViewerUser(HttpUser):
    """services/web: an unauthenticated public viewer polling occupancy on
    an interval. No login, no per-user state beyond which lot it's watching."""

    host = API_URL
    weight = 6
    fixed_count = PUBLIC_VIEWER_FIXED_COUNT
    wait_time = between(2, 5)

    @task(5)
    def list_lots(self):
        self.client.get("/api/v1/parking-lots", name="/api/v1/parking-lots")

    @task(4)
    def get_lot(self):
        lot = _random_lot()
        self.client.get(f"/api/v1/parking-lots/{lot['id']}", name="/api/v1/parking-lots/[id]")

    @task(1)
    def get_missing_lot(self):
        with self.client.get(
            "/api/v1/parking-lots/999999999", name="/api/v1/parking-lots/[id] [missing]", catch_response=True,
        ) as res:
            _expect_status(res, 404)


class ManagerUser(HttpUser):
    """services/manager: a signed-in NUTFes executive-committee member
    nudging a lot's manual count. Auth is a raw Google ID token re-verified
    on every request (app/deps.py's get_current_general_user_label) — no
    session of ours — so this class just holds one fake credential for its
    lifetime, mirroring one signed-in browser tab."""

    host = API_URL
    weight = 3
    fixed_count = MANAGER_FIXED_COUNT
    wait_time = between(2, 6)

    def on_start(self):
        index = _next_general_user_index()
        self.email = general_user_email(index)
        self.headers = {"Authorization": f"Bearer {fake_google_credential(self.email)}"}

    @task(5)
    def adjust_increment(self):
        lot = _random_lot()
        self.client.post(
            f"/api/v1/parking-lots/{lot['id']}/adjust", json={"delta": 1, "note": "load-test"},
            headers=self.headers, name="/api/v1/parking-lots/[id]/adjust [+1]",
        )

    @task(3)
    def adjust_decrement(self):
        lot = _random_lot()
        self.client.post(
            f"/api/v1/parking-lots/{lot['id']}/adjust", json={"delta": -1, "note": "load-test"},
            headers=self.headers, name="/api/v1/parking-lots/[id]/adjust [-1]",
        )

    @task(1)
    def adjust_wrong_email_format(self):
        """Exercises app/google_auth.py's NUTFES_EMAIL_PATTERN rejection
        branch — a Google account that isn't in executive-committee format."""
        bad_headers = {"Authorization": f"Bearer {fake_google_credential('someone@gmail.com')}"}
        lot = _random_lot()
        with self.client.post(
            f"/api/v1/parking-lots/{lot['id']}/adjust", json={"delta": 1}, headers=bad_headers,
            name="/api/v1/parking-lots/[id]/adjust [bad email]", catch_response=True,
        ) as res:
            _expect_status(res, 401)

    @task(1)
    def adjust_missing_lot(self):
        with self.client.post(
            "/api/v1/parking-lots/999999999/adjust", json={"delta": 1}, headers=self.headers,
            name="/api/v1/parking-lots/[id]/adjust [missing lot]", catch_response=True,
        ) as res:
            _expect_status(res, 404)

    @task(1)
    def adjust_missing_auth_header(self):
        """Distinct branch from adjust_wrong_email_format: no Authorization
        header at all (app/deps.py's get_current_general_user_label
        "Google ID token is required" 401)."""
        lot = _random_lot()
        with self.client.post(
            f"/api/v1/parking-lots/{lot['id']}/adjust", json={"delta": 1},
            name="/api/v1/parking-lots/[id]/adjust [missing auth]", catch_response=True,
        ) as res:
            _expect_status(res, 401)


class AdminConsoleUser(HttpUser):
    """services/admin-web: the full admin console — auth lifecycle plus
    devices/parking-lots/admin-users CRUD. Uses a real cookie jar
    (HttpUser.client is a requests.Session) so the HttpOnly refresh-token
    cookie set by /auth/google round-trips automatically on /auth/refresh,
    exactly like a browser."""

    host = API_URL
    weight = 1
    fixed_count = ADMIN_CONSOLE_FIXED_COUNT
    wait_time = between(1, 4)

    def on_start(self):
        self._login(SEED_ADMIN_EMAIL)

    def _login(self, email: str) -> None:
        res = self.client.post(
            "/api/v1/auth/google", json={"id_token": fake_google_credential(email)}, name="/api/v1/auth/google",
        )
        self.token = res.json()["access_token"]

    @property
    def auth_headers(self) -> dict:
        return {"Authorization": f"Bearer {self.token}"}

    @task(4)
    def list_devices(self):
        self.client.get("/api/v1/devices", headers=self.auth_headers, name="/api/v1/devices")

    @task(3)
    def get_device_detail(self):
        device = _random_device()
        self.client.get(f"/api/v1/devices/{device['id']}", headers=self.auth_headers, name="/api/v1/devices/[id]")

    @task(3)
    def list_device_commands(self):
        device = _random_device()
        self.client.get(
            f"/api/v1/devices/{device['id']}/commands", headers=self.auth_headers,
            name="/api/v1/devices/[id]/commands",
        )

    @task(2)
    def list_all_activities(self):
        self.client.get(
            "/api/v1/parking-lots/activities", headers=self.auth_headers, name="/api/v1/parking-lots/activities",
        )

    @task(2)
    def list_lot_activities(self):
        lot = _random_lot()
        self.client.get(
            f"/api/v1/parking-lots/{lot['id']}/activities", headers=self.auth_headers,
            name="/api/v1/parking-lots/[id]/activities",
        )

    @task(2)
    def list_lot_events(self):
        # since/until sometimes set — exercises ParkingEventRepository's
        # optional date-range filter branches, which an unfiltered call
        # never touches.
        lot = _random_lot()
        params = {}
        if random.random() < 0.5:
            params["since"] = now_iso()
        if random.random() < 0.5:
            params["until"] = now_iso()
        self.client.get(
            f"/api/v1/parking-lots/{lot['id']}/events", params=params, headers=self.auth_headers,
            name="/api/v1/parking-lots/[id]/events",
        )

    @task(2)
    def update_lot(self):
        # Vary which field is present so ParkingLotRepository.update's two
        # independent "if not None" branches both get exercised.
        lot = _random_lot()
        payload = {"capacity": random.randint(1, 200)}
        if random.random() < 0.5:
            payload["name"] = f"{lot['name']}-r{uuid.uuid4().hex[:4]}"
        self.client.patch(
            f"/api/v1/parking-lots/{lot['id']}", json=payload,
            headers=self.auth_headers, name="/api/v1/parking-lots/[id] [patch]",
        )

    @task(2)
    def queue_command(self):
        device = _random_device()
        self.client.post(
            f"/api/v1/devices/{device['id']}/commands",
            json={"command_type": random.choice(COMMAND_TYPES), "requested_by": "load-test"},
            headers=self.auth_headers, name="/api/v1/devices/[id]/commands",
        )

    @task(2)
    def update_device(self):
        # Varies which fields are present so DeviceRepository.update's three
        # independent "if not None" branches (code/name/parking_lot_id) all
        # get exercised, not just the name-only case.
        device = _random_device()
        payload = {"name": f"load-test-{uuid.uuid4().hex[:6]}"}
        if random.random() < 0.5:
            payload["device_code"] = f"{device['device_code']}-r{uuid.uuid4().hex[:4]}"
        if random.random() < 0.5:
            payload["parking_lot_id"] = _random_lot()["id"]
        self.client.patch(
            f"/api/v1/devices/{device['id']}", json=payload,
            headers=self.auth_headers, name="/api/v1/devices/[id] [patch]",
        )

    @task(1)
    def get_missing_device(self):
        with self.client.get(
            "/api/v1/devices/999999999", headers=self.auth_headers,
            name="/api/v1/devices/[id] [missing]", catch_response=True,
        ) as res:
            _expect_status(res, 404)

    @task(1)
    def update_missing_device(self):
        with self.client.patch(
            "/api/v1/devices/999999999", json={"name": "no-such-device"}, headers=self.auth_headers,
            name="/api/v1/devices/[id] [patch, missing]", catch_response=True,
        ) as res:
            _expect_status(res, 404)

    @task(1)
    def update_device_bad_lot(self):
        """Exercises DeviceUsecase.update_device's "parking lot not found"
        branch — distinct from the device-not-found branch above."""
        device = _random_device()
        with self.client.patch(
            f"/api/v1/devices/{device['id']}", json={"parking_lot_id": 999999999}, headers=self.auth_headers,
            name="/api/v1/devices/[id] [patch, bad lot]", catch_response=True,
        ) as res:
            _expect_status(res, 404)

    @task(2)
    def reset_lot(self):
        lot = _random_lot()
        target = random.choice(["current", "system"])
        self.client.post(
            f"/api/v1/parking-lots/{lot['id']}/reset",
            json={"count": random.randint(0, 20), "target": target, "note": "load-test"},
            headers=self.auth_headers, name="/api/v1/parking-lots/[id]/reset",
        )

    @task(1)
    def reset_missing_lot(self):
        """Exercises ParkingLotUsecase.reset_count's 404 branch."""
        with self.client.post(
            "/api/v1/parking-lots/999999999/reset",
            json={"count": 1, "target": "current"}, headers=self.auth_headers,
            name="/api/v1/parking-lots/[id]/reset [missing]", catch_response=True,
        ) as res:
            _expect_status(res, 404)

    @task(1)
    def reset_all(self):
        target = random.choice(["current", "system"])
        self.client.post(
            "/api/v1/parking-lots/reset-all", json={"target": target, "note": "load-test"},
            headers=self.auth_headers, name="/api/v1/parking-lots/reset-all",
        )

    @task(2)
    def create_and_delete_device(self):
        lot = _random_lot()
        code = f"load-test-ephemeral-{uuid.uuid4().hex[:10]}"
        create_res = self.client.post(
            "/api/v1/devices", json={"device_code": code, "parking_lot_id": lot["id"]},
            headers=self.auth_headers, name="/api/v1/devices [create]",
        )
        if create_res.ok:
            device_id = create_res.json()["id"]
            # A brand-new device has never sent a heartbeat/event yet —
            # exercises DeviceUsecase.is_online's last_seen_at-is-None
            # branch, which the seeded pool (already pinged by DeviceUser
            # within the first tick or two) essentially never hits.
            self.client.get(
                f"/api/v1/devices/{device_id}", headers=self.auth_headers, name="/api/v1/devices/[id]",
            )
            self.client.delete(
                f"/api/v1/devices/{device_id}", headers=self.auth_headers, name="/api/v1/devices/[id] [delete]",
            )

    @task(2)
    def create_and_delete_parking_lot(self):
        name = f"load-test-ephemeral-{uuid.uuid4().hex[:10]}"
        create_res = self.client.post(
            "/api/v1/parking-lots", json={"name": name, "capacity": random.randint(1, 100)},
            headers=self.auth_headers, name="/api/v1/parking-lots [create]",
        )
        if create_res.ok:
            lot_id = create_res.json()["id"]
            self.client.delete(
                f"/api/v1/parking-lots/{lot_id}", headers=self.auth_headers,
                name="/api/v1/parking-lots/[id] [delete]",
            )

    @task(1)
    def delete_lot_with_device_conflict(self):
        """Targets a lot that actually has a device (not just any random
        seeded lot — see _random_lot_with_device, needed since
        SEED_DEVICE_COUNT can leave most lots device-free) — exercises
        ParkingLotUsecase.delete_parking_lot's 409 branch, which a real
        admin console would only hit by mistake. Picking a device-free lot
        here would actually delete one of the shared seeded lots instead of
        hitting the conflict, breaking every other concurrent user still
        referencing it for the rest of the run."""
        lot = _random_lot_with_device()
        with self.client.delete(
            f"/api/v1/parking-lots/{lot['id']}", headers=self.auth_headers,
            name="/api/v1/parking-lots/[id] [delete, conflict]", catch_response=True,
        ) as res:
            _expect_status(res, 409)

    @task(2)
    def admin_users_lifecycle(self):
        # Letters-only suffix: NUTFES_EMAIL_PATTERN's surname segment has no
        # room for digits (uuid4().hex would 422 on the schema's format
        # validator every time) — see locust_common.general_user_email's
        # docstring for the same mistake caught elsewhere by an actual run.
        suffix = "".join(random.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(6))
        email = f"88.z.tmp{suffix}.nutfes@gmail.com"
        create_res = self.client.post(
            "/api/v1/admin-users", json={"email": email}, headers=self.auth_headers,
            name="/api/v1/admin-users [create]",
        )
        if create_res.ok:
            user_id = create_res.json()["id"]
            self.client.delete(
                f"/api/v1/admin-users/{user_id}", headers=self.auth_headers,
                name="/api/v1/admin-users/[id] [delete]",
            )

    @task(1)
    def admin_users_duplicate_conflict(self):
        """Exercises AdminUserUsecase.create_user's 409 branch."""
        with self.client.post(
            "/api/v1/admin-users", json={"email": SEED_ADMIN_EMAIL}, headers=self.auth_headers,
            name="/api/v1/admin-users [create, conflict]", catch_response=True,
        ) as res:
            _expect_status(res, 409)

    @task(1)
    def refresh_after_user_deleted(self):
        """Deletes an admin whose refresh cookie is still live, then tries
        to use it. Originally aimed at AuthUsecase.refresh's "user not
        found" branch (record exists, owning user doesn't) — but
        admin_refresh_tokens.user_id is ON DELETE CASCADE (see
        app/models/admin_refresh_token.py), so deleting the user deletes
        their refresh token row too. That branch is therefore dead code
        under the current schema (unreachable through the API, confirmed
        empirically here rather than assumed — see README.md), and this
        instead lands on the "record is None" branch, same as
        refresh_with_forged_cookie. Kept as a real regression check: if
        that cascade were ever dropped, this would start failing instead of
        the API 500ing on an orphaned row. The temp admin's login goes
        through a bare `requests.post`, not self.client, so its Set-Cookie
        never overwrites this Locust user's own session cookie jar."""
        suffix = "".join(random.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(6))
        temp_email = f"88.z.rm{suffix}.nutfes@gmail.com"
        create_res = self.client.post(
            "/api/v1/admin-users", json={"email": temp_email}, headers=self.auth_headers,
            name="/api/v1/admin-users [create]",
        )
        if not create_res.ok:
            return
        temp_user_id = create_res.json()["id"]

        login_res = requests.post(
            f"{API_URL}/api/v1/auth/google", json={"id_token": fake_google_credential(temp_email)},
        )
        temp_refresh_cookie = login_res.cookies.get("trapa_admin_rt") if login_res.ok else None

        self.client.delete(
            f"/api/v1/admin-users/{temp_user_id}", headers=self.auth_headers,
            name="/api/v1/admin-users/[id] [delete]",
        )

        if temp_refresh_cookie is None:
            return
        with self.client.post(
            "/api/v1/auth/refresh", cookies={"trapa_admin_rt": temp_refresh_cookie},
            name="/api/v1/auth/refresh [user deleted]", catch_response=True,
        ) as res:
            _expect_status(res, 401)

    @task(1)
    def delete_missing_admin_user(self):
        with self.client.delete(
            "/api/v1/admin-users/999999999", headers=self.auth_headers,
            name="/api/v1/admin-users/[id] [delete, missing]", catch_response=True,
        ) as res:
            _expect_status(res, 404)

    @task(1)
    def create_admin_user_bad_format(self):
        """Exercises AdminUserCreate's pydantic field_validator (422, not
        401 — this is a schema-level rejection before any usecase runs)."""
        with self.client.post(
            "/api/v1/admin-users", json={"email": "not-nutfes-format@gmail.com"}, headers=self.auth_headers,
            name="/api/v1/admin-users [create, bad format]", catch_response=True,
        ) as res:
            _expect_status(res, 422)

    @task(1)
    def list_admin_users(self):
        self.client.get("/api/v1/admin-users", headers=self.auth_headers, name="/api/v1/admin-users")

    @task(3)
    def auth_me(self):
        self.client.get("/api/v1/auth/me", headers=self.auth_headers, name="/api/v1/auth/me")

    @task(2)
    def auth_refresh(self):
        res = self.client.post("/api/v1/auth/refresh", name="/api/v1/auth/refresh")
        if res.ok:
            self.token = res.json()["access_token"]

    @task(1)
    def bad_auth(self):
        """Exercises get_current_admin_user's 401 branches: a garbage
        Authorization header (invalid signature -> jwt.PyJWTError)."""
        with self.client.get(
            "/api/v1/devices", headers={"Authorization": "Bearer not-a-real-token"},
            name="/api/v1/devices [bad auth]", catch_response=True,
        ) as res:
            _expect_status(res, 401)

    @task(1)
    def bad_auth_missing_header(self):
        """Distinct branch from bad_auth above: no Authorization header at
        all (app/deps.py's get_current_admin_user "Authorization header is
        required" 401, not the invalid-signature one)."""
        with self.client.get(
            "/api/v1/devices", name="/api/v1/devices [missing auth]", catch_response=True,
        ) as res:
            _expect_status(res, 401)

    @task(1)
    def forged_token_unknown_user(self):
        """A token that's validly *signed* (we know the load-test stack's
        JWT_SECRET — see locust_common.forge_admin_access_token) but names a
        user id that doesn't exist — exercises get_current_admin_user's
        "user not found" branch, unreachable via bad_auth's garbage-token
        case since that fails signature verification first."""
        forged = forge_admin_access_token("999999999")
        with self.client.get(
            "/api/v1/devices", headers={"Authorization": f"Bearer {forged}"},
            name="/api/v1/devices [forged token]", catch_response=True,
        ) as res:
            _expect_status(res, 401)

    @task(1)
    def login_garbage_token(self):
        """A completely non-JWT-shaped id_token — exercises
        app.google_auth._decode_unverified_payload's malformed-token except
        branch (only reachable in GOOGLE_AUTH_TEST_MODE, which this stack
        runs with)."""
        with self.client.post(
            "/api/v1/auth/google", json={"id_token": "not-a-jwt-at-all"},
            name="/api/v1/auth/google [garbage token]", catch_response=True,
        ) as res:
            _expect_status(res, 401)

    @task(1)
    def login_unverified_email(self):
        """A well-formed credential with email_verified=False — exercises
        verify_google_id_token's "email is missing or unverified" branch."""
        with self.client.post(
            "/api/v1/auth/google",
            json={"id_token": fake_google_credential(SEED_ADMIN_EMAIL, email_verified=False)},
            name="/api/v1/auth/google [unverified email]", catch_response=True,
        ) as res:
            _expect_status(res, 401)

    @task(1)
    def login_rejected_non_allowlisted(self):
        """A correctly NUTFes-formatted account that was never added to the
        admin allow-list — exercises AuthUsecase.login_with_google's 401
        branch (distinct from google_auth's format-rejection branch, which
        ManagerUser.adjust_wrong_email_format already covers)."""
        email = general_user_email(_next_general_user_index())
        with self.client.post(
            "/api/v1/auth/google", json={"id_token": fake_google_credential(email)},
            name="/api/v1/auth/google [not allow-listed]", catch_response=True,
        ) as res:
            _expect_status(res, 401)

    @task(1)
    def logout_then_refresh_then_relogin(self):
        """Logs out (revokes + clears the refresh cookie), confirms a
        refresh now fails with no cookie to send (AuthUsecase.refresh's
        "refresh token missing" branch), then logs back in so this user's
        remaining tasks keep a working session."""
        self.client.post("/api/v1/auth/logout", name="/api/v1/auth/logout")
        with self.client.post(
            "/api/v1/auth/refresh", name="/api/v1/auth/refresh [after logout]", catch_response=True,
        ) as res:
            _expect_status(res, 401)
        self._login(SEED_ADMIN_EMAIL)

    @task(1)
    def logout_without_cookie(self):
        """Exercises AuthUsecase.logout's no-op early return (no cookie to
        revoke) — a bare requests.post (not self.client) so this Locust
        user's own session cookie doesn't get attached and defeat the point.
        Always 204: logout is deliberately idempotent/side-effect-free
        either way, so there's nothing for _expect_status to check beyond
        "didn't 500"."""
        requests.post(f"{API_URL}/api/v1/auth/logout")

    @task(1)
    def refresh_with_forged_cookie(self):
        """A refresh cookie present but not matching any DB record —
        distinct from logout_then_refresh_then_relogin's "missing entirely"
        case, this exercises AuthUsecase.refresh's "invalid or expired"
        branch. "trapa_admin_rt" is app/config.py's refresh_token_cookie_name
        default (docker-compose.load.yml doesn't override it)."""
        with self.client.post(
            "/api/v1/auth/refresh", cookies={"trapa_admin_rt": "not-a-real-refresh-token"},
            name="/api/v1/auth/refresh [forged cookie]", catch_response=True,
        ) as res:
            _expect_status(res, 401)


# --- Optional step-load shape for capacity testing -------------------------
# Holds DeviceUser/ManagerUser/AdminConsoleUser at their realistic fixed
# headcounts (same LOCUST_DEVICE_COUNT/LOCUST_MANAGER_COUNT/LOCUST_ADMIN_COUNT
# as a normal run) and steps PublicViewerUser up through a list of target
# counts, holding each for a fixed duration — public-viewer traffic is the
# one class whose real-world headcount is genuinely unbounded (anyone at the
# event can open the page), so it's the one worth finding a ceiling for.
#
# Only defined when LOCUST_STEP_LOAD is set, since a LoadTestShape present
# in the file makes Locust ignore --users/--spawn-rate/--run-time entirely
# — scripts/run-load-test.sh's plain fixed-level runs must not pick this up.
# Run via scripts/run-step-load-test.sh instead. See README.md.
if os.environ.get("LOCUST_STEP_LOAD"):
    from locust import LoadTestShape

    _STEP_VIEWER_COUNTS = [
        int(x) for x in os.environ.get("LOCUST_STEP_VIEWER_COUNTS", "10,25,50,100,200,400,800").split(",")
    ]
    _STEP_STAGE_SECONDS = int(os.environ.get("LOCUST_STEP_STAGE_SECONDS", "60"))
    _STEP_SPAWN_RATE = int(os.environ.get("LOCUST_STEP_SPAWN_RATE", "20"))
    # PublicViewerUser must NOT also have a fixed_count set (leave
    # LOCUST_VIEWER_COUNT unset) — it needs to be the one weighted class
    # left to absorb this shape's growing target above the fixed baseline.
    _STEP_FIXED_BASELINE = DEVICE_USER_FIXED_COUNT + MANAGER_FIXED_COUNT + ADMIN_CONSOLE_FIXED_COUNT

    class StepViewerLoadShape(LoadTestShape):
        """Stage i (0-indexed) runs from i*_STEP_STAGE_SECONDS to
        (i+1)*_STEP_STAGE_SECONDS, targeting _STEP_VIEWER_COUNTS[i] viewers
        plus the fixed device/manager/admin baseline. Ends the run (returns
        None) once every stage has been held."""

        def tick(self):
            run_time = self.get_run_time()
            stage_index = int(run_time // _STEP_STAGE_SECONDS)
            if stage_index >= len(_STEP_VIEWER_COUNTS):
                return None
            viewer_count = _STEP_VIEWER_COUNTS[stage_index]
            return (viewer_count + _STEP_FIXED_BASELINE, _STEP_SPAWN_RATE)
