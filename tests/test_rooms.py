"""Rooms: each room runs its own activity without disturbing the others."""

import json

import pytest
from fastapi.testclient import TestClient

from marquee.api import create_app
from marquee.config import parse_config

CONFIG = """
server: {data_dir: "%s"}
devices:
  - {id: tv, type: mock, room: Theater, poll_interval: 0}
  - {id: atv, type: mock, room: Theater, poll_interval: 0}
  - {id: lr_tv, type: mock, room: Living Room, poll_interval: 0}
  - {id: roku, type: mock, room: Living Room, poll_interval: 0}
  - {id: amp, type: mock, poll_interval: 0}            # shared, no room
activities:
  - id: movie
    name: Movie
    start:
      - {device: tv, command: power_on}
      - {device: atv, command: power_on}
  - id: theater_music
    name: Theater music
    room: Theater
    start:
      - {device: amp, command: power_on}
  - id: lr_roku
    name: Roku
    start:
      - {device: lr_tv, command: power_on}
      - {device: roku, command: power_on}
    controls: {volume: lr_tv}
  - id: party
    name: Party
    start:
      - {device: amp, command: power_on}
      - {device: roku, command: power_on}
      - {device: tv, command: power_on}
"""


@pytest.fixture
def rig(tmp_path):
    app = create_app(config=parse_config(CONFIG % tmp_path, env={}))
    with TestClient(app) as c:
        yield c, app.state.ctl if hasattr(app.state, "ctl") else None, tmp_path


def power(c, dev):
    return c.get(f"/api/devices/{dev}").json()["state"].get("power")


def test_rooms_are_listed_and_activities_get_a_room(rig):
    c, _, _ = rig
    s = c.get("/api/status").json()
    assert s["rooms"] == ["Theater", "Living Room"]
    rooms = {a["id"]: a["room"] for a in s["activities"]}
    # from its devices / set explicitly / from its devices / spans rooms -> house-wide
    assert rooms == {"movie": "Theater", "theater_music": "Theater", "lr_roku": "Living Room", "party": ""}


def test_starting_in_one_room_leaves_the_other_running(rig):
    c, _, _ = rig
    c.post("/api/activities/movie/start?wait=true")
    r = c.post("/api/activities/lr_roku/start?wait=true").json()
    assert r["room"] == "Living Room" and r["status"] == "active"
    rooms = c.get("/api/activity").json()["rooms"]
    assert rooms["Theater"]["current"] == "movie" and rooms["Theater"]["status"] == "active"
    assert rooms["Living Room"]["current"] == "lr_roku"
    assert power(c, "tv") == "on" and power(c, "lr_tv") == "on"

    # switching inside the Theater only touches Theater devices
    c.post("/api/activities/theater_music/start?wait=true")
    assert power(c, "tv") == "off" and power(c, "lr_tv") == "on"


def test_stop_and_all_off_are_per_room(rig):
    c, _, _ = rig
    c.post("/api/activities/movie/start?wait=true")
    c.post("/api/activities/lr_roku/start?wait=true")
    r = c.post("/api/activity/stop?room=Theater&wait=true").json()
    assert r["status"] == "idle" and r["rooms"]["Living Room"]["current"] == "lr_roku"
    assert power(c, "tv") == "off" and power(c, "roku") == "on"

    c.post("/api/activities/movie/start?wait=true")
    c.post("/api/all-off?room=Living Room&wait=true")
    assert power(c, "roku") == "off" and power(c, "tv") == "on"

    c.post("/api/all-off?wait=true")                        # no room: the whole house
    assert power(c, "tv") == "off"
    rooms = c.get("/api/activity").json()["rooms"]
    assert all(r["current"] is None for r in rooms.values())


def test_a_device_in_use_elsewhere_is_not_switched_off(rig):
    c, _, _ = rig
    c.post("/api/activities/theater_music/start?wait=true")    # Theater uses the shared amp
    c.post("/api/activities/party/start?wait=true")            # house-wide, also uses the amp
    r = c.post("/api/activity/stop?room=&wait=true").json()     # stop the party
    assert r["status"] == "idle"
    assert power(c, "amp") == "on"                              # Theater music still needs it
    skipped = [s for s in r["steps"] if s["status"] == "skipped"]
    assert any("Theater music" in s.get("reason", "") for s in skipped)


def test_remote_follows_the_room(rig):
    c, _, _ = rig
    c.post("/api/activities/lr_roku/start?wait=true")
    c.post("/api/activities/movie/start?wait=true")
    r = c.post("/api/remote/volume_up?room=Living Room")
    assert r.status_code == 200 and r.json()["device"] == "lr_tv"
    assert c.post("/api/remote/volume_up?room=Garage").status_code == 409


def test_running_activities_survive_a_restart(tmp_path):
    cfg = CONFIG % tmp_path
    with TestClient(create_app(config=parse_config(cfg, env={}))) as c:
        c.post("/api/activities/movie/start?wait=true")
        c.post("/api/activities/lr_roku/start?wait=true")
    saved = json.loads((tmp_path / "state.json").read_text())
    assert saved["rooms"] == {"Theater": "movie", "Living Room": "lr_roku"}

    (tmp_path / "state.json").write_text(json.dumps({"current": "movie"}))   # pre-rooms state file
    with TestClient(create_app(config=parse_config(cfg, env={}))) as c:
        assert c.get("/api/activity?room=Theater").json()["current"] == "movie"
