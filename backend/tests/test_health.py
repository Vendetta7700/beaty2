from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from app import main


def test_health_ok(monkeypatch):
    monkeypatch.setattr(main, "check_database", lambda: None)
    response = TestClient(main.app).get("/api/health")
    assert response.status_code == 200
    assert response.json()["database"] == "ok"


def test_health_database_unavailable(monkeypatch):
    def unavailable():
        raise OperationalError("health", {}, Exception("unavailable"))
    monkeypatch.setattr(main, "check_database", unavailable)
    response = TestClient(main.app).get("/api/health")
    assert response.status_code == 503
