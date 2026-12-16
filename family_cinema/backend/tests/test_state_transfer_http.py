import pytest
from ingress_identity import ingress_client
from sqlalchemy import event

from family_cinema.main import create_app
from family_cinema.state_transfer import MAX_TRANSFER_BYTES


BASE = "/api/state-transfer"
PEER = ("172.30.32.2", 50123)
HEADER = {"X-Family-Cinema-Transfer": "1"}
JSON = {**HEADER, "Content-Type": "application/json"}


@pytest.fixture
def admin(settings):
    with ingress_client(create_app(settings.model_copy(update={"ingress_only": True})), client=PEER) as client:
        yield client


@pytest.mark.parametrize("action", ["export", "preview", "import"])
def test_transfer_requires_admin_ingress_and_custom_header(action, client, admin):
    spoofed = {**HEADER, "X-Forwarded-For": PEER[0], "X-Admin": "true"}
    assert client.post(f"{BASE}/{action}", headers=spoofed).status_code == 403
    assert admin.post(f"{BASE}/{action}").status_code == 403


def test_transfer_rejects_unbounded_or_unexpected_inputs(admin):
    assert admin.post(f"{BASE}/export", headers=HEADER, content=b"input").status_code == 413
    assert admin.post(f"{BASE}/import", headers=HEADER, content=b"{}").status_code == 415
    assert admin.post(f"{BASE}/preview?extra=true", headers=JSON, content=b"{}").status_code == 400
    assert admin.post(f"{BASE}/preview", headers={**JSON, "Content-Encoding": "gzip"}).status_code == 400
    assert admin.post(f"{BASE}/preview", headers=JSON, content=b"x" * (MAX_TRANSFER_BYTES + 1)).status_code == 413
    response = admin.post(f"{BASE}/import", headers=JSON, content=b'{"unexpected":"synthetic-secret"}')
    assert 400 <= response.status_code < 500
    assert "synthetic-secret" not in response.text


def test_admin_can_download_and_preview_attachment(admin):
    download = admin.post(f"{BASE}/export", headers=HEADER)
    assert download.is_success
    assert download.headers["cache-control"] == "no-store"
    assert download.headers["content-disposition"] == 'attachment; filename="family-cinema-state.json"'
    preview = admin.post(f"{BASE}/preview", headers=JSON, content=download.content)
    assert preview.is_success
    assert preview.json()["counts"] == {"watchlist": 0, "progress": 0, "library": 0}
    assert preview.json()["reauthorization"] == []


def test_settings_screen_and_transfer_only_select_provider_names(admin):
    admin.put("/api/settings/provider-keys/tmdb", json={"key": "synthetic-value"}).raise_for_status()
    engine = admin.app.state.session_factory.kw["bind"]
    queries = []

    def observe(_conn, _cursor, sql, _params, _ctx, _many):
        if "provider_keys" in sql and sql.lstrip().upper().startswith("SELECT"):
            queries.append(sql)

    event.listen(engine, "before_cursor_execute", observe)
    try:
        assert admin.get("/api/settings").json()["provider_keys"]["tmdb"]
        bundle = admin.post(f"{BASE}/export", headers=HEADER)
        bundle.raise_for_status()
        assert b"synthetic-value" not in bundle.content
        admin.post(f"{BASE}/preview", headers=JSON, content=bundle.content).raise_for_status()
    finally:
        event.remove(engine, "before_cursor_execute", observe)
    assert queries and all("provider_keys.key" not in sql and "SELECT *" not in sql for sql in queries)
