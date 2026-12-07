import asyncio
import logging

from fastapi.testclient import TestClient

from family_cinema.main import create_app


def test_slow_request_logs_only_route_template_and_status(settings, caplog):
    app = create_app(settings)

    @app.post("/api/latency-test/{item}")
    async def slow(item: str):
        await asyncio.sleep(1.05)
        return {"ok": True}

    with TestClient(app) as client, caplog.at_level(logging.WARNING):
        response = client.post("/api/latency-test/synthetic-private-path?secret=synthetic-private-query",
                               json={"key": "synthetic-private-body"},
                               headers={"Authorization": "Bearer synthetic-private-header"})
        assert response.status_code == 200
        assert "route=/api/latency-test/{item} status=200 elapsed_ms=" in caplog.text
        assert "synthetic-private-" not in caplog.text
        caplog.clear()
        assert client.get("/api/health").is_success
        assert "Slow API request" not in caplog.text
