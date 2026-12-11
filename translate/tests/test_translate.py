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


def test_languages_fetched_from_the_page(client, monkeypatch):
    """Getting languages from the page: refused until the plugin may reach the model hosts, then fetched through
    MeshFu's own download (stand-in files here) and installed."""
    import io, json, os, time, zipfile
    from meshfu.plugin_host import host as HOST
    hosts = "internet:fetch@raw.githubusercontent.com,argos-net.com"
    st = client.get("/api/translate", headers=H).json()
    assert not st["can_fetch"] and "es" in st["offered"] and st["job"]["state"] == ""
    r = client.post("/api/translate/fetch", json={"langs": ["es"]}, headers=H)
    assert r.status_code == 409 and "Permissions" in r.json()["detail"]
    assert client.post("/api/translate/fetch", json={"langs": ["xx"]}, headers=H).status_code == 400

    def model(a, b):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("m/metadata.json", json.dumps({"from_code": a, "to_code": b}))
            z.writestr("m/sentencepiece.model", b"sp")
            z.writestr("m/model/model.bin", b"bin")
        return buf.getvalue()
    index = [{"from_code": "es", "to_code": "en", "links": ["https://argos-net.com/v1/translate-es_en-1_0.argosmodel"]},
             {"from_code": "en", "to_code": "es", "links": ["https://argos-net.com/v1/translate-en_es-1_0.argosmodel"]}]
    asked = []

    def download(self, url, name, max_bytes=0, progress=None, timeout=60):     # what MeshFu would fetch, checked as it does
        self._check("internet:fetch@" + url.split("/")[2])
        asked.append(url)
        data = json.dumps(index).encode() if url.endswith("index.json") else model(*url.rsplit("-", 2)[1].split("_"))
        open(os.path.join(self.data_dir, name), "wb").write(data)
        return len(data)
    monkeypatch.setattr(HOST.Ctx, "download", download)
    client.put("/api/plugins/v2/translate/permissions", json={"optional": [hosts]}, headers=H)
    assert client.get("/api/translate", headers=H).json()["can_fetch"]
    assert client.post("/api/translate/fetch", json={"langs": ["es"]}, headers=H).json()["state"] == "working"
    for _ in range(100):
        st = client.get("/api/translate", headers=H).json()
        if st["job"]["state"] != "working":
            break
        time.sleep(0.05)
    assert st["job"]["state"] == "done", st["job"]
    assert sorted(st["job"]["got"]) == ["en_es", "es_en"] and {"en", "es"} <= set(st["languages"])
    assert asked[0].endswith("index.json") and len(asked) == 3
