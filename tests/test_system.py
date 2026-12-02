import asyncio
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import tarfile
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from marquee import __version__, system
from marquee.api import create_app

ROOT = Path(__file__).resolve().parent.parent
CONFIG = """\
# my config
server:
  title: Sys
  data_dir: {data}
devices:
  - {{id: avr, type: mock, poll_interval: 0}}
activities: []
"""


@pytest.fixture
def client(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(CONFIG.format(data=tmp_path / "data"))
    with TestClient(create_app(cfg)) as c:
        yield c, cfg, tmp_path / "data"


def test_version_parsing():
    pv = system.parse_version
    assert pv("v1.2.10") > pv("1.2.9") > pv("1.2.9rc1") > pv("1.2.9b2") > pv("1.2.9b1") > pv("1.2.8")


def test_token_lifecycle(client):
    c, _, data = client
    assert c.get("/api/status").status_code == 200
    tok = c.post("/api/system/token", json={"generate": True}).json()["token"]
    assert len(tok) >= 24
    assert c.get("/api/status").status_code == 401
    h = {"Authorization": f"Bearer {tok}"}
    assert c.get("/api/status", headers=h).status_code == 200
    assert json.loads((data / "secrets.json").read_text())["MARQUEE_API_TOKEN"] == tok
    assert c.post("/api/system/token", json={"token": "short"}, headers=h).status_code == 422
    assert c.post("/api/system/token", json={"token": ""}, headers=h).status_code == 200
    assert c.get("/api/status").status_code == 200


def test_backup_and_restore_roundtrip(client):
    c, cfg, data = client
    c.put("/api/config/secrets/HUE_KEY", json={"value": "s3cret"})
    (data / "devices" / "avr").mkdir(parents=True, exist_ok=True)
    (data / "devices" / "avr" / "credentials.json").write_text('{"k": 1}')
    r = c.get("/api/system/backup")
    assert r.status_code == 200 and r.headers["content-type"] == "application/gzip"
    blob = r.content
    names = tarfile.open(fileobj=io.BytesIO(blob)).getnames()
    assert {"config.yaml", "secrets.json", "devices/avr/credentials.json", "marquee-backup.json"} <= set(names)

    # wreck things, then restore
    raw = c.get("/api/config/raw").json()
    c.put("/api/config/raw", json={"version": raw["version"], "text": raw["text"].replace("title: Sys", "title: Broken")})
    c.delete("/api/config/secrets/HUE_KEY")
    assert c.get("/api/info").json()["title"] == "Broken"
    r = c.post("/api/system/restore", content=blob, headers={"Content-Type": "application/gzip"})
    assert r.status_code == 200, r.text
    assert c.get("/api/info").json()["title"] == "Sys"
    assert json.loads((data / "secrets.json").read_text())["HUE_KEY"] == "s3cret"
    assert "# my config" in cfg.read_text()


def _evil_tar(name: str) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for n, body in (("marquee-backup.json", b"{}"), (name, b"x")):
            ti = tarfile.TarInfo(n)
            ti.size = len(body)
            t.addfile(ti, io.BytesIO(body))
    return buf.getvalue()


@pytest.mark.parametrize("name", ["../../etc/passwd", "/etc/shadow", "devices/../../x", "plugins/evil.py"])
def test_restore_rejects_unexpected_paths(client, name):
    c, _, _ = client
    r = c.post("/api/system/restore", content=_evil_tar(name))
    assert r.status_code == 422
    assert c.post("/api/system/restore", content=b"not a tarball").status_code == 422


def test_update_check_from_github(client, monkeypatch):
    c, _, _ = client
    releases = [
        {"tag_name": "v9.9.9b1", "prerelease": True, "draft": False, "body": "beta",
         "assets": [{"name": "marquee-9.9.9b1-py3-none-any.whl", "browser_download_url": "https://x/b.whl"},
                    {"name": "SHA256SUMS", "browser_download_url": "https://x/sums"}]},
        {"tag_name": "v9.0.0", "prerelease": False, "draft": False, "body": "New stuff", "name": "9.0.0",
         "assets": [{"name": "marquee-9.0.0-py3-none-any.whl", "browser_download_url": "https://x/a.whl"},
                    {"name": "SHA256SUMS", "browser_download_url": "https://x/sums"}]},
        {"tag_name": "v0.0.1", "prerelease": False, "draft": False, "assets": []},
    ]
    real = httpx.AsyncClient
    monkeypatch.setattr(system.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=releases))))
    assert c.get("/api/system/update/check").status_code == 409  # no repo configured
    monkeypatch.setenv("MARQUEE_UPDATE_REPO", "derek/marquee")
    r = c.get("/api/system/update/check").json()
    assert r["available"] and r["latest"]["version"] == "9.0.0" and r["current"] == __version__
    assert "_assets" not in r
    monkeypatch.setenv("MARQUEE_UPDATE_CHANNEL", "beta")
    assert c.get("/api/system/update/check").json()["latest"]["version"] == "9.9.9b1"
    # installing is refused off the Pi image
    assert c.post("/api/system/update/install", json={}).status_code == 501


def test_system_info_and_helper_socket(client, tmp_path, monkeypatch):
    c, _, _ = client
    info = c.get("/api/system/info").json()
    assert info["version"] == __version__ and info["appliance"] is False
    assert c.get("/api/system/wifi/scan").status_code == 501  # no helper socket

    sock = str(tmp_path / "h.sock")
    seen = []

    async def handle(reader, writer):
        req = json.loads(await reader.readline())
        seen.append(req)
        if req["cmd"] == "wifi-scan":
            writer.write(json.dumps({"ok": True, "result": [{"ssid": "Home", "signal": 80}]}).encode())
        else:
            writer.write(json.dumps({"ok": False, "error": "nope"}).encode())
        await writer.drain()
        writer.close()

    async def go():
        srv = await asyncio.start_unix_server(handle, sock)
        monkeypatch.setattr(system, "HELPER_SOCKET", sock)
        try:
            assert await system.helper("wifi-scan") == [{"ssid": "Home", "signal": 80}]
            with pytest.raises(Exception, match="nope"):
                await system.helper("hostname", name="x")
        finally:
            srv.close()

    asyncio.run(go())
    assert seen[1] == {"cmd": "hostname", "args": {"name": "x"}}


def _load_helper():
    path = ROOT / "image/stage-marquee/01-marquee/files/marquee-system"
    loader = importlib.machinery.SourceFileLoader("marquee_system_helper", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def test_root_helper_validation(tmp_path, monkeypatch):
    h = _load_helper()
    monkeypatch.setattr(h, "UPDATES", tmp_path)
    wheel = tmp_path / "marquee-1.2.3-py3-none-any.whl"
    wheel.write_bytes(b"wheel-bytes")
    sha = hashlib.sha256(b"wheel-bytes").hexdigest()
    assert h._check_wheel(str(wheel), sha)[1] == "1.2.3"
    with pytest.raises(h.Fail, match="checksum"):
        h._check_wheel(str(wheel), "0" * 64)
    other = tmp_path.parent / "marquee-1.2.3-py3-none-any.whl"
    other.write_bytes(b"x")
    with pytest.raises(h.Fail, match="invalid update file"):
        h._check_wheel(str(other), sha)
    for bad in ({"ssid": ""}, {"ssid": "a" * 40}, {"ssid": "ok", "password": "short"}, {"ssid": "x\ny"}):
        with pytest.raises(h.Fail):
            h.wifi_connect(bad)
    for bad in ("-bad", "has space", "x" * 64, "UPPER_and_underscore"):
        with pytest.raises(h.Fail):
            h.set_hostname({"name": bad})
    with pytest.raises(h.Fail):
        h.net_set({"interface": "eth0; reboot"})
    with pytest.raises(h.Fail):
        h.power({"action": "format"})
    # unknown commands are refused by the dispatcher
    import subprocess, sys as _sys
    p = subprocess.run([_sys.executable, str(ROOT / "image/stage-marquee/01-marquee/files/marquee-system")],
                       input='{"cmd": "rm-rf", "args": {}}\n', capture_output=True, text=True)
    assert json.loads(p.stdout) == {"ok": False, "error": "unknown command"}
