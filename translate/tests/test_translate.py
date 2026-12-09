import pytest
from fastapi.testclient import TestClient
from meshfu.api.app import create_app
from meshfu.config import Config

H = {"Authorization": "Bearer tok"}


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c:
        yield c


def test_translation_routes_without_models(client):
    st = client.get("/api/translate", headers=H).json()
    assert st["pairs"] == [] and "names" in st
    r = client.post("/api/translate", json={"text": "Necesitamos agua en el campamento norte", "to": "en"}, headers=H)
    assert r.status_code in (200, 400, 503)                      # no model on a fresh server: left alone or refused with words, never an error page
    assert client.post("/api/translate", json={"text": "", "to": "en"}, headers=H).status_code in (400, 503)
    client.put("/api/plugins/v2/translate", json={"enabled": False}, headers=H)
    assert client.get("/api/translate", headers=H).status_code == 404
