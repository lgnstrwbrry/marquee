"""Fix (resend a device's start commands), room icons and colour themes."""

import pytest
from fastapi.testclient import TestClient

from marquee.api import create_app
from marquee.config import ConfigError, parse_config

CONFIG = """
server: {data_dir: "%s"}
devices:
  - {id: projector, type: mock, room: Theater, poll_interval: 0}
  - {id: avr, type: mock, room: Theater, poll_interval: 0}
  - {id: amp, type: mock, room: Theater, poll_interval: 0}
activities:
  - id: movie
    name: Movie
    start:
      - parallel:
          - {device: projector, command: power_on}
          - {device: avr, command: power_on}
      - {delay: 0.01}
      - {device: avr, command: set_input, args: {input: hdmi1}}
    controls: {volume: amp}     # the amp is only the volume device: no step turns it on
"""


@pytest.fixture
def client(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(CONFIG % tmp_path)
    app = create_app(config_path=str(cfg))
    with TestClient(app) as c:
        yield c


def test_fix_plan_lists_each_devices_commands(client):
    plan = {p["device"]: p["steps"] for p in client.get("/api/activities/movie/fix").json()}
    assert len(plan["projector"]) == 1 and "power on" in plan["projector"][0]
    assert len(plan["avr"]) == 2 and "hdmi1" in plan["avr"][1]


def test_fix_resends_even_when_already_on(client):
    assert client.post("/api/activities/movie/fix").status_code == 409     # not running yet
    client.post("/api/activities/movie/start?wait=true")
    r = client.post("/api/activities/movie/fix?wait=true", json={"device": "avr"}).json()
    assert r["status"] == "active" and r["phase"] is None
    sent = [s for s in r["steps"] if s["status"] == "ok"]
    # power_on is sent again although the AVR is on; the projector is left alone
    assert len(sent) == 2 and all("projector" not in s["label"].lower() for s in sent)
    assert not [s for s in r["steps"] if s["status"] == "skipped"]
    r = client.post("/api/activities/movie/fix?wait=true").json()           # everything
    assert sum(s["status"] == "ok" for s in r["steps"]) >= 4


def test_fix_covers_a_device_only_used_for_volume(client):
    plan = {p["device"]: p for p in client.get("/api/activities/movie/fix").json()}
    assert plan["amp"]["steps"] == ["amp: power on"]          # synthesised: forced power on
    assert "volume_up" in plan["amp"]["commands"]             # any single code can be sent too
    client.post("/api/activities/movie/start?wait=true")
    client.post("/api/devices/amp/commands/power_off")
    r = client.post("/api/activities/movie/fix?wait=true", json={"device": "amp"}).json()
    assert [(s["label"], s["status"]) for s in r["steps"]] == [("amp: power on", "ok")]
    assert client.get("/api/devices/amp").json()["state"]["power"] == "on"
    # "Resend everything" includes it as well
    r = client.post("/api/activities/movie/fix?wait=true").json()
    assert any(s["label"] == "amp: power on" for s in r["steps"])


def test_room_icon_and_theme_round_trip(client):
    v = client.get("/api/config").json()["version"]
    client.put("/api/config/rooms/Theater", json={"icon": "projector", "version": v})
    s = client.get("/api/status").json()
    assert s["room_icons"] == {"Theater": "projector"} and s["rooms"] == ["Theater"]
    client.put("/api/config/rooms/Theater", json={"icon": None})
    assert client.get("/api/status").json()["room_icons"] == {}
    assert "rooms:" not in client.get("/api/config/raw").json()["text"]

    assert client.get("/api/status").json()["theme"] == "marquee"
    assert client.put("/api/config/theme", json={"theme": "velvet"}).status_code == 200
    assert client.get("/api/status").json()["theme"] == "velvet"
    assert client.put("/api/config/theme", json={"theme": "pink"}).status_code == 400

    # the style is separate from the colour theme, and the default isn't written down
    assert client.get("/api/status").json()["style"] == "marquee"
    assert client.put("/api/config/style", json={"style": "70s"}).status_code == 200
    s = client.get("/api/status").json()
    assert (s["style"], s["theme"]) == ("70s", "velvet")
    assert client.put("/api/config/style", json={"style": "40s"}).status_code == 400
    assert client.put("/api/config/style", json={"style": "marquee"}).status_code == 200
    assert "style:" not in client.get("/api/config/raw").json()["text"]


def test_bad_theme_in_config_is_rejected(tmp_path):
    with pytest.raises(ConfigError):
        parse_config("server: {theme: plaid}\n", env={})
    with pytest.raises(ConfigError):
        parse_config("server: {style: 40s}\n", env={})
