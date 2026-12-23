import os
import pytest
from fastapi.testclient import TestClient
from medroute.app import create_app
from medroute.settings import Settings

def test_settings_reject_non_postgres():
    with pytest.raises(ValueError):
        Settings("A", "sqlite:///unsafe.db")
    with pytest.raises(ValueError):
        Settings("unknown", "postgresql+psycopg://u@localhost/db")

@pytest.mark.parametrize("mis", ["A", "B"])
def test_health_with_real_database(mis):
    url = os.environ.get(f"TEST_DATABASE_{mis}")
    if not url:
        pytest.skip(f"TEST_DATABASE_{mis} required")
    with TestClient(create_app(Settings(mis, url))) as client:
        assert client.get("/healthz").json() == {"ok": True, "mis": mis}
        for path in ("/docs", "/openapi.json", "/redoc"):
            assert client.get(path).status_code == 404
