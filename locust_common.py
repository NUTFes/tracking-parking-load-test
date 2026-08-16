"""Shared constants + helpers used by both scripts/seed.py (provisions fixture
data before a run) and locustfile.py (the actual load generator). Keeping
these in one module means both always agree on the admin email, the API URL,
and how a test-mode Google credential is built.
"""
import json
import os
import time
from pathlib import Path

import jwt

API_URL = os.environ.get("LOAD_API_URL", "http://localhost:28000")
API_PREFIX = f"{API_URL}/api/v1"

# Pre-seeded into the load-test database's admin allow-list by
# scripts/stack-up.sh (via services/api/scripts/manage_admin_allowlist.py),
# mirroring services/e2e/helpers/constants.ts's SEED_ADMIN_EMAIL.
SEED_ADMIN_EMAIL = "88.l.loadtest.nutfes@gmail.com"

SEED_DATA_PATH = Path(__file__).parent / "seed-data.json"

# Any string works here: app.google_auth._decode_unverified_payload (only
# reachable when GOOGLE_AUTH_TEST_MODE=true, see docker-compose.load.yml)
# decodes the JWT payload without ever checking the signature, so signing
# with a throwaway key is enough — same trick as
# services/e2e/helpers/google-sign-in.ts's fakeGoogleCredential.
_UNVERIFIED_SIGNING_KEY = "load-test-unused-signing-key"

# Must match docker-compose.load.yml's JWT_SECRET exactly — used only to
# forge a validly-*signed* admin access token for a user id that doesn't
# exist (app/deps.py's get_current_admin_user "user not found" branch),
# which is otherwise unreachable without knowing the real signing key.
ADMIN_JWT_SECRET = "load-test-secret-not-for-production"


def fake_google_credential(email: str, email_verified: bool = True) -> str:
    return jwt.encode(
        {"email": email, "email_verified": email_verified}, _UNVERIFIED_SIGNING_KEY, algorithm="HS256"
    )


def forge_admin_access_token(user_id: str) -> str:
    now = int(time.time())
    return jwt.encode(
        {"sub": user_id, "email": "nobody@example.com", "iat": now, "exp": now + 900},
        ADMIN_JWT_SECRET,
        algorithm="HS256",
    )


def general_user_email(index: int) -> str:
    """Deterministic NUTFes-format email for a simulated manager-console
    user, e.g. index 0 -> "88.a.usera.nutfes@gmail.com". No allow-list
    registration needed — app/google_auth.py accepts any correctly
    formatted account for the general-user (manager) role.

    NUTFES_EMAIL_PATTERN's surname segment is letters-only (no digits), so
    the index is encoded as two letter positions instead of appending a
    number — appending the raw index here was a real bug caught by an
    actual load-test run: every ManagerUser request 401'd on "email format
    doesn't match" until this was fixed."""
    initial = chr(ord("a") + (index % 26))
    surname_letter = chr(ord("a") + ((index // 26) % 26))
    return f"88.{initial}.user{surname_letter}.nutfes@gmail.com"


def load_seed_data() -> dict:
    if not SEED_DATA_PATH.exists():
        raise FileNotFoundError(
            f"{SEED_DATA_PATH} not found — run `python scripts/seed.py` (or scripts/run-load-test.sh, "
            "which does this for you) against a running stack first."
        )
    return json.loads(SEED_DATA_PATH.read_text())


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")
