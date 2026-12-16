import logging

import httpx
import pytest
from fastapi.testclient import TestClient
from ingress_identity import ingress_client
from pydantic import SecretStr

from family_cinema.main import create_app
from family_cinema.settings import store_provider_key


PROVIDERS = ("tmdb", "omdb", "common_sense_media")
SUPERVISOR = ("172.30.32.2", 12345)
SYNTHETIC_KEY = "synthetic-check-private-value"
CHECK_HEADERS = {"X-Family-Cinema-Check": "1"}


@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize("result", ["connected", "invalid_key", "rate_limited", "timeout", "unavailable", "redirect", "malformed"])
def test_provider_checks_use_stored_key_and_sanitize_diagnostics(settings, caplog, provider, result):
    caplog.set_level(logging.DEBUG, logger="httpx")
    caplog.set_level(logging.DEBUG, logger="httpcore.http11")
    calls = []

    def mock_provider(request):
        calls.append((request.url.host, request.url.path))
        if provider == "tmdb":
            assert calls[-1] == ("api.themoviedb.org", "/3/authentication")
            assert request.headers["authorization"] == f"Bearer {SYNTHETIC_KEY}"
            assert not request.url.query
            body = {"success": True, "status_message": SYNTHETIC_KEY}
        elif provider == "omdb":
            assert calls[-1] == ("www.omdbapi.com", "/")
            assert request.url.params["apikey"] == SYNTHETIC_KEY
            body = {"Response": "True", "imdbID": "tt0111161", "Type": "movie", "Title": SYNTHETIC_KEY}
        else:
            assert calls[-1] == ("api.commonsense.org", "/api/v3/reviews")
            assert request.headers["x-api-key"] == SYNTHETIC_KEY
            assert request.url.params["size"] == "1"
            body = {"data": [], "message": SYNTHETIC_KEY}
        # A provider could echo its key in response headers recorded by httpcore's debug trace.
        logging.getLogger("httpcore.http11").debug("receive_response_headers.complete %s", SYNTHETIC_KEY)
        if result == "timeout":
            raise httpx.ReadTimeout(SYNTHETIC_KEY, request=request)
        if result == "redirect":
            return httpx.Response(307, headers={"Location": "https://redirect.invalid/" + SYNTHETIC_KEY})
        if result == "malformed":
            return httpx.Response(200, json={"unexpected": SYNTHETIC_KEY})
        status = {"connected": 200, "invalid_key": 403, "rate_limited": 429, "unavailable": 503}[result]
        return httpx.Response(status, json=body if status == 200 else {"Error": SYNTHETIC_KEY})

    transport = httpx.MockTransport(mock_provider)
    app = create_app(settings.model_copy(update={"ingress_only": True}), tmdb_transport=transport,
                     omdb_transport=transport, common_sense_transport=transport)
    with ingress_client(app, client=SUPERVISOR, headers=CHECK_HEADERS) as client:
        path = f"/api/settings/{provider}/test"
        assert client.post(path).json()["status"] == "not_configured"
        assert not calls
        # Populate only the test database, without scheduling the partner sync worker.
        with app.state.session_factory() as session:
            store_provider_key(session, provider, SecretStr(SYNTHETIC_KEY))
        response = client.post(path)
        assert response.is_success
        assert response.json()["status"] == ("unavailable" if result in ("redirect", "malformed") else result)
        assert len(calls) == 1
        assert SYNTHETIC_KEY not in response.text
        assert SYNTHETIC_KEY not in caplog.text


def test_provider_checks_require_admin_ingress_and_take_no_input(settings):
    spoofed = {**CHECK_HEADERS, "X-Forwarded-For": SUPERVISOR[0], "X-Admin": "true"}
    with TestClient(create_app(settings)) as direct:
        for provider in PROVIDERS:
            assert direct.post(f"/api/settings/{provider}/test", headers=spoofed).status_code == 403

    app = create_app(settings.model_copy(update={"ingress_only": True}))
    with ingress_client(app, client=SUPERVISOR) as admin:
        for provider in PROVIDERS:
            path = f"/api/settings/{provider}/test"
            cross_origin = {"Origin": "https://untrusted.invalid"}
            assert admin.post(path, headers=cross_origin, data={"test": "1"}).status_code == 403
            preflight = admin.options(path, headers={**cross_origin, "Access-Control-Request-Method": "POST",
                                                     "Access-Control-Request-Headers": "x-family-cinema-check"})
            assert "access-control-allow-origin" not in preflight.headers
            for inputs in ({"params": {"url": "remote.invalid"}}, {"json": {"key": SYNTHETIC_KEY}}):
                response = admin.post(path, headers=CHECK_HEADERS, **inputs)
                assert response.status_code == 422
                assert SYNTHETIC_KEY not in response.text
