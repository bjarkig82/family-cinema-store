"""Synthetic identities for tests that exercise an already verified Ingress."""
from fastapi.testclient import TestClient


SUPERVISOR_PEER = ("172.30.32.2", 12345)
ADMIN_ID = "a" * 32
VIEWER_ID = "b" * 32


def identity_headers(user_id=ADMIN_ID, *, admin=True):
    return {
        "X-Remote-User-Id": user_id,
        "X-Remote-User-Groups": "system-admin" if admin else "system-users",
    }


def ingress_client(app, *, client=SUPERVISOR_PEER, headers=None):
    app.state.supervisor_version.supported = True
    app.state.supervisor_version.expires = float("inf")
    return TestClient(app, client=client, headers={**identity_headers(), **(headers or {})})
