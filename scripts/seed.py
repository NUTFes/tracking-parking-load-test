#!/usr/bin/env python3
"""Provisions fixture data the load test needs before any virtual user
starts: parking lots + devices (created through the real API, using an
admin access token obtained the same test-mode way
services/e2e/helpers/api-client.ts does) plus a couple of commands already
queued so DeviceUser's very first heartbeat has something to ack.

Writes services/load-test/seed-data.json, which locustfile.py reads at
import time. Idempotent is not a goal here — this always creates fresh rows
(unique names via a run-scoped suffix) so it's safe to re-run against a
freshly torn-down-and-recreated stack.
"""
import json
import os
import sys
import time
import uuid

import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from locust_common import API_PREFIX, SEED_ADMIN_EMAIL, SEED_DATA_PATH, fake_google_credential  # noqa: E402

PARKING_LOT_COUNT = int(os.environ.get("SEED_PARKING_LOT_COUNT", "10"))
DEVICES_PER_LOT = int(os.environ.get("SEED_DEVICES_PER_LOT", "3"))
# Total device count, distributed round-robin starting from lot 0 — takes
# over from DEVICES_PER_LOT when set, for scenarios where devices aren't
# evenly spread across lots (e.g. only one lot actually has hardware
# installed, unlike the uniform-per-lot default below).
DEVICE_COUNT_OVERRIDE = os.environ.get("SEED_DEVICE_COUNT")
GENERAL_USER_COUNT = int(os.environ.get("SEED_GENERAL_USER_COUNT", "10"))

RUN_SUFFIX = uuid.uuid4().hex[:8]


def _raise_for_status(res: requests.Response, label: str) -> None:
    if not res.ok:
        raise RuntimeError(f"{label} failed: {res.status_code} {res.text}")


def get_admin_token() -> str:
    res = requests.post(f"{API_PREFIX}/auth/google", json={"id_token": fake_google_credential(SEED_ADMIN_EMAIL)})
    _raise_for_status(res, "admin login")
    return res.json()["access_token"]


def create_parking_lot(token: str, index: int) -> dict:
    res = requests.post(
        f"{API_PREFIX}/parking-lots",
        headers={"Authorization": f"Bearer {token}"},
        json={"name": f"load-test-lot-{RUN_SUFFIX}-{index}", "capacity": 50},
    )
    _raise_for_status(res, "create parking lot")
    return res.json()


def create_device(token: str, lot_id: int, index: int) -> dict:
    res = requests.post(
        f"{API_PREFIX}/devices",
        headers={"Authorization": f"Bearer {token}"},
        json={"device_code": f"load-test-dev-{RUN_SUFFIX}-{index}", "parking_lot_id": lot_id},
    )
    _raise_for_status(res, "create device")
    return res.json()


def queue_command(token: str, device_id: int, command_type: str) -> None:
    res = requests.post(
        f"{API_PREFIX}/devices/{device_id}/commands",
        headers={"Authorization": f"Bearer {token}"},
        json={"command_type": command_type, "requested_by": "load-test seed"},
    )
    _raise_for_status(res, "queue command")


def main() -> None:
    print(f"==> Seeding load-test fixtures against {API_PREFIX} (run suffix {RUN_SUFFIX})")
    token = get_admin_token()

    lots = [create_parking_lot(token, i) for i in range(PARKING_LOT_COUNT)]
    print(f"==> Created {len(lots)} parking lots")

    devices = []
    if DEVICE_COUNT_OVERRIDE is not None:
        total_devices = int(DEVICE_COUNT_OVERRIDE)
        for i in range(total_devices):
            lot = lots[i % len(lots)]
            device = create_device(token, lot["id"], i)
            devices.append(device)
    else:
        for lot in lots:
            for i in range(DEVICES_PER_LOT):
                device = create_device(token, lot["id"], f"{lot['id']}-{i}")
                devices.append(device)
    print(f"==> Created {len(devices)} devices")

    # Give ~1 in 3 devices a command already queued, so heartbeat/ack
    # branches are exercised from the very first tick instead of only after
    # AdminConsoleUser's queue_command task happens to fire first.
    for i, device in enumerate(devices):
        if i % 3 == 0:
            queue_command(token, device["id"], "restart")

    seed_data = {
        "created_at": time.time(),
        "run_suffix": RUN_SUFFIX,
        "admin_email": SEED_ADMIN_EMAIL,
        "parking_lots": [{"id": lot["id"], "name": lot["name"]} for lot in lots],
        "devices": [
            {
                "id": d["id"],
                "device_code": d["device_code"],
                "parking_lot_id": d["parking_lot_id"],
                "api_key": d["api_key"],
            }
            for d in devices
        ],
        "general_user_count": GENERAL_USER_COUNT,
    }
    SEED_DATA_PATH.write_text(json.dumps(seed_data, indent=2, ensure_ascii=False))
    print(f"==> Wrote {SEED_DATA_PATH}")


if __name__ == "__main__":
    main()
