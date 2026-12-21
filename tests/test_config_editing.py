import json
import os
import shutil
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from marquee.api import create_app

CONFIG = """\
# Theater config: this comment must survive edits
server:
  title: Test
  data_dir: {data}

devices:
  # the receiver
  - id: avr
    name: Receiver
    type: mock
    inputs: {{appletv: MPLAY}}
    poll_interval: 0
  - {{id: appletv, name: Apple TV, type: mock, poll_interval: 0}}

activities:
  - id: atv
    name: Apple TV
    start:
      - {{device: avr, command: power_on}}
      - {{device: appletv, command: power_on}}
      - wait_for: {{device: avr, key: power, equals: "on", timeout: 5}}
    controls: {{volume: avr, transport: appletv}}
"""


@pytest.fixture
def env(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(CONFIG.format(data=tmp_path / "data"))
    app = create_app(cfg)
    with TestClient(app) as c:
        yield c, cfg, tmp_path / "data"


def version(c):
    return c.get("/api/config").json()["version"]


def test_snapshot_and_schema(env):
    c, _, _ = env
    snap = c.get("/api/config").json()
    assert [d["id"] for d in snap["devices"]] == ["avr", "appletv"]
    assert snap["activities"][0]["controls"] == {"volume": "avr", "transport": "appletv"}
    schema = c.get("/api/config/schema").json()
    integra = schema["drivers"]["integra"]
    assert integra["input_presets"]["STRM BOX"] == "11"
    assert any(f["key"] == "host" and f["required"] for f in integra["options"])
    assert "projector" in [i["name"] for i in schema["icons"]]


def test_add_device_preserves_comments_and_goes_live(env):
    c, cfg, data = env
    r = c.post("/api/config/devices", json={"version": version(c), "device": {
        "id": "tv", "name": "LG C5", "type": "mock", "inputs": {"avr": "HDMI_2"}, "poll_interval": 0, "room": ""}})
    assert r.status_code == 200, r.text
    text = cfg.read_text()
    assert "this comment must survive edits" in text and "# the receiver" in text
    assert "room" not in text  # empty values are dropped
    assert any(d["id"] == "tv" for d in c.get("/api/devices").json())  # hot reloaded
    assert len(list((data / "config-backups").glob("*.yaml"))) == 1


def test_secrets_never_written_to_yaml(env):
    c, cfg, data = env
    r = c.post("/api/config/devices", json={"version": version(c), "device": {
        "id": "pj", "type": "pjlink", "host": "10.0.0.9", "password": "hunter2", "poll_interval": 0}})
    assert r.status_code == 200, r.text
    text = cfg.read_text()
    assert "hunter2" not in text and "${PJ_PASSWORD}" in text
    secrets_file = data / "secrets.json"
    assert json.loads(secrets_file.read_text())["PJ_PASSWORD"] == "hunter2"
    assert oct(secrets_file.stat().st_mode & 0o777) == "0o600"
    snap = c.get("/api/config").json()
    assert {"name": "PJ_PASSWORD", "stored": True, "env": False} in snap["secrets"]
    assert "hunter2" not in json.dumps(snap)


def test_rename_device_updates_activities(env):
    c, cfg, _ = env
    dev = next(d for d in c.get("/api/config").json()["devices"] if d["id"] == "avr")
    dev["id"] = "receiver"
    r = c.put("/api/config/devices/avr", json={"version": version(c), "device": dev})
    assert r.status_code == 200, r.text
    act = yaml.safe_load(cfg.read_text())["activities"][0]
    assert act["start"][0]["device"] == "receiver"
    assert act["start"][2]["wait_for"]["device"] == "receiver"
    assert act["controls"]["volume"] == "receiver"


def test_delete_device_in_use_is_refused(env):
    c, _, _ = env
    r = c.delete(f"/api/config/devices/avr?version={version(c)}")
    assert r.status_code == 422 and "Apple TV" in r.json()["detail"]


def test_invalid_change_is_rejected_and_file_untouched(env):
    c, cfg, _ = env
    before = cfg.read_text()
    act = {"id": "bad", "name": "Bad", "start": [{"device": "ghost", "command": "power_on"}]}
    r = c.post("/api/config/activities", json={"version": version(c), "activity": act})
    assert r.status_code == 422 and "ghost" in r.json()["detail"]
    assert cfg.read_text() == before


def test_version_conflict(env):
    c, _, _ = env
    stale = version(c)
    act = {"id": "music", "name": "Music", "start": [{"device": "avr", "command": "power_on"}]}
    assert c.post("/api/config/activities", json={"version": stale, "activity": act}).status_code == 200
    act2 = {"id": "games", "name": "Games", "start": [{"device": "avr", "command": "power_on"}]}
    assert c.post("/api/config/activities", json={"version": stale, "activity": act2}).status_code == 409


def test_activity_edit_reorder_delete(env):
    c, cfg, _ = env
    act = {"id": "music", "name": "Music", "icon": "music", "start": [
        {"parallel": [{"device": "avr", "command": "power_on"}, {"device": "appletv", "command": "power_on"}]},
        {"device": "avr", "command": "set_input", "args": {"input": "appletv"}, "retries": 2},
        {"wait_for": {"device": "avr", "key": "power", "equals": "on", "timeout": 2}},
        {"delay": 0.1}], "controls": {"volume": "avr"}, "buttons": []}
    assert c.post("/api/config/activities", json={"version": version(c), "activity": act}).status_code == 200
    assert [a["id"] for a in c.get("/api/activities").json()] == ["atv", "music"]
    assert "{device: avr, command: set_input, args: {input: appletv}, retries: 2}" in cfg.read_text()
    assert yaml.safe_load(cfg.read_text())["activities"][1]["start"][2]["wait_for"]["equals"] == "on"
    assert c.post("/api/activities/music/start?wait=true").json()["status"] == "active"
    r = c.post("/api/config/reorder", json={"version": version(c), "section": "activities", "ids": ["music", "atv"]})
    assert r.status_code == 200
    assert [a["id"] for a in c.get("/api/activities").json()] == ["music", "atv"]
    assert c.delete(f"/api/config/activities/music?version={version(c)}").status_code == 409  # running
    c.post("/api/activity/stop?wait=true")
    assert c.delete(f"/api/config/activities/music?version={version(c)}").status_code == 200
    assert [a["id"] for a in c.get("/api/activities").json()] == ["atv"]


def test_raw_edit_and_backup_restore(env):
    c, cfg, _ = env
    raw = c.get("/api/config/raw").json()
    bad = c.put("/api/config/raw", json={"version": raw["version"], "text": "devices: [:::"})
    assert bad.status_code == 422
    new_text = raw["text"].replace("title: Test", "title: Renamed")
    assert c.put("/api/config/raw", json={"version": raw["version"], "text": new_text}).status_code == 200
    assert c.get("/api/info").json()["title"] == "Renamed"
    backups = c.get("/api/config/backups").json()
    assert backups
    r = c.post(f"/api/config/backups/{backups[0]['name']}/restore", json={})
    assert r.status_code == 200
    assert c.get("/api/info").json()["title"] == "Test"
    assert c.post("/api/config/backups/..%2Fconfig.yaml/restore", json={}).status_code in (404, 405, 422)
    store = c.app.state.controller.store
    with pytest.raises(Exception, match="no backup"):
        store.restore("../config.yaml", None)


def test_test_connection_endpoint(env):
    c, _, _ = env
    ok = c.post("/api/config/devices/test", json={"device": {"id": "x", "type": "mock"}}).json()
    assert ok["ok"] is True and ok["state"]["power"] == "off"
    bad = c.post("/api/config/devices/test", json={"device": {"id": "y", "type": "pjlink", "host": "127.0.0.1", "port": 1}}).json()
    assert bad["ok"] is False and bad["error"]


def test_editing_can_be_disabled(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(CONFIG.format(data=tmp_path / "d").replace("title: Test", "title: Test\n  config_editing: false"))
    with TestClient(create_app(cfg)) as c:
        assert c.get("/api/info").json()["config_editing"] is False
        assert c.get("/api/config").status_code == 403


DUP = """server:
  data_dir: a
  data_dir: b
devices: []
activities: []
"""


def test_repeated_key_is_explained_and_can_be_fixed(tmp_path):
    """Issue #4: Marquee starts, Settings says which key and line, and saving a fixed file works."""
    from fastapi.testclient import TestClient

    from marquee.api import create_app

    cfg = tmp_path / "config.yaml"
    cfg.write_text(DUP.replace(" b", f" {tmp_path}"))
    with TestClient(create_app(cfg)) as c:
        r = c.get("/api/config")
        assert r.status_code == 422 and "'data_dir' twice" in r.json()["detail"] and "line 3" in r.json()["detail"]
        raw = c.get("/api/config/raw").json()
        assert c.put("/api/config/raw", json=raw).status_code == 422
        fixed = raw["text"].replace("  data_dir: a\n", "")
        assert c.put("/api/config/raw", json={"text": fixed, "version": raw["version"]}).status_code == 200
        assert c.get("/api/config").status_code == 200


def test_check_reports_a_repeated_key(tmp_path, capsys):
    import pytest

    from marquee.__main__ import main

    cfg = tmp_path / "config.yaml"
    cfg.write_text(DUP)
    with pytest.raises(SystemExit) as e:
        main(["--config", str(cfg), "--check"])
    assert e.value.code == 2 and "'data_dir' twice" in capsys.readouterr().err


async def test_a_value_the_driver_cannot_use_is_a_clear_error():
    import pytest

    from marquee.config import parse_config
    from marquee.devices import DeviceManager
    from marquee.drivers.base import DriverError
    from marquee.events import EventBus

    dm = DeviceManager(parse_config("devices: [{id: avr, type: mock, name: Amp}]", env={}), EventBus())
    await dm.start()
    try:
        with pytest.raises(DriverError, match="Amp: set volume"):
            await dm.execute("avr", "set_volume", {"level": "loud"})
    finally:
        await dm.stop()
