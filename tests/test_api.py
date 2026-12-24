import pytest
from fastapi.testclient import TestClient

from marquee.api import create_app
from marquee.config import parse_config

CONFIG = """
server: {api_token: "t0ken", data_dir: "%s"}
devices:
  - {id: avr, type: mock, inputs: {appletv: MPLAY}, poll_interval: 0}
  - {id: appletv, type: mock, poll_interval: 0}
activities:
  - id: atv
    name: Apple TV
    start:
      - {device: avr, command: power_on}
      - {device: appletv, command: power_on}
      - {device: avr, command: set_input, args: {input: appletv}}
    controls: {volume: avr, transport: appletv, navigation: appletv}
"""

AUTH = {"Authorization": "Bearer t0ken"}


@pytest.fixture
def client(tmp_path):
    app = create_app(config=parse_config(CONFIG % tmp_path, env={}))
    with TestClient(app) as c:
        yield c


def test_auth_required(client):
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/info").json()["auth_required"] is True
    assert client.get("/api/status").status_code == 401
    assert client.get("/api/status", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert client.get("/api/status", headers=AUTH).status_code == 200


def test_activity_flow_and_remote(client):
    r = client.post("/api/activities/atv/start?wait=true", headers=AUTH)
    assert r.status_code == 200 and r.json()["status"] == "active"

    r = client.post("/api/remote/volume_up", headers=AUTH)
    assert r.status_code == 200
    dev = client.get("/api/devices/avr", headers=AUTH).json()
    assert dev["state"]["volume"] == 40.5 and dev["state"]["input"] == "appletv"

    assert client.post("/api/remote/select", headers=AUTH).json()["device"] == "appletv"
    assert client.post("/api/remote/bogus", headers=AUTH).status_code == 400

    r = client.post("/api/activity/stop?wait=true", headers=AUTH)
    assert r.json()["status"] == "idle"
    assert client.post("/api/remote/volume_up", headers=AUTH).status_code == 409


def test_device_commands_and_errors(client):
    r = client.post("/api/devices/avr/commands/set_volume", json={"level": 33}, headers=AUTH)
    assert r.status_code == 200
    assert client.get("/api/devices/avr", headers=AUTH).json()["state"]["volume"] == 33
    assert client.post("/api/devices/avr/commands/nope", headers=AUTH).status_code == 400
    assert client.post("/api/devices/avr/commands/set_volume", json={"bad": 1}, headers=AUTH).status_code == 502
    assert client.post("/api/devices/ghost/commands/power_on", headers=AUTH).status_code == 502
    assert client.post("/api/activities/ghost/start", headers=AUTH).status_code == 404


def test_app_updates_reach_open_phones(client):
    from marquee import __version__
    r = client.get("/")
    assert f'data-version="{__version__}"' in r.text and f'src="app.js?v={__version__}"' in r.text
    assert f'href="style.css?v={__version__}"' in r.text
    assert client.get(f"/app.js?v={__version__}").headers["cache-control"] == "no-cache"
    assert client.get("/api/status", headers=AUTH).json()["version"] == __version__


def test_websocket_hello_and_events(client):
    with client.websocket_connect("/ws?token=t0ken") as ws:
        hello = ws.receive_json()
        assert hello["type"] == "hello" and hello["activities"][0]["id"] == "atv"
        client.post("/api/devices/avr/commands/power_on", headers=AUTH)
        seen = set()
        for _ in range(10):
            ev = ws.receive_json()
            seen.add(ev["type"])
            if "device_state" in seen:
                break
        assert "device_state" in seen


def test_websocket_rejects_bad_token(client):
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws?token=wrong") as ws:
            ws.receive_json()


def test_web_app_served(client):
    r = client.get("/")
    assert r.status_code == 200 and "Marquee" in r.text
    assert client.get("/app.js").status_code == 200
    assert client.get("/settings.js").status_code == 200


def test_explicit_power_commands_are_not_skipped_when_forced(tmp_path):
    from fastapi.testclient import TestClient

    from marquee.api import create_app
    cfg = tmp_path / "config.yaml"
    cfg.write_text(f'server: {{data_dir: "{tmp_path / "data"}"}}\ndevices: [{{id: m, type: mock}}]\nactivities: []\n')
    with TestClient(create_app(cfg)) as c:
        assert c.post("/api/devices/m/commands/power_on").json()["skipped"] is False
        assert c.post("/api/devices/m/commands/power_on").json()["skipped"] is True   # believed already on
        r = c.post("/api/devices/m/commands/power_on", json={"force": True}).json()  # Devices tab "Power on"
        assert r["skipped"] is False
