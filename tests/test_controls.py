"""The Remote tab must have something to drive even when an activity's controls aren't set."""

import os

from marquee.config import Controls, parse_config
from marquee.controls import effective_controls
from marquee.drivers import get_driver_class


def _theater():
    cfg = parse_config(open(os.path.join(os.path.dirname(__file__), "..", "config.theater.yaml")).read(),
                       env={"PANASONIC_PLAYER_KEY": ""})
    drivers = {dc.id: get_driver_class(dc.type)(dc) for dc in cfg.devices}
    return cfg, drivers


def test_worked_out_controls_match_the_hand_written_ones():
    cfg, drivers = _theater()
    for act in cfg.activities:
        written = act.controls.model_dump()
        act.controls = Controls()  # as if built in Settings without picking remote devices
        assert effective_controls(act, drivers).model_dump() == written, act.id


def test_explicit_controls_win_and_only_gaps_are_filled():
    cfg, drivers = _theater()
    act = next(a for a in cfg.activities if a.id == "atv_tv")
    act.controls = Controls(volume="tv")
    c = effective_controls(act, drivers)
    assert (c.volume, c.navigation, c.transport) == ("tv", "appletv", "appletv")


def test_remote_volume_works_without_explicit_controls(tmp_path):
    from fastapi.testclient import TestClient

    from marquee.api import create_app
    cfg = tmp_path / "config.yaml"
    cfg.write_text(f"""server: {{data_dir: "{tmp_path / 'data'}"}}
devices:
  - {{id: player, type: mock, capabilities: [power, navigation, transport]}}
  - {{id: amp, type: mock, capabilities: [power, input, volume, mute]}}
activities:
  - id: watch
    name: Watch
    start:
      - {{device: amp, command: power_on}}
      - {{device: player, command: power_on}}
""")
    with TestClient(create_app(cfg)) as c:
        act = c.get("/api/activities").json()[0]
        assert act["controls"] == {"volume": "amp", "transport": "player", "navigation": "player"}
        assert act["controls_set"] == {}
        assert c.post("/api/activities/watch/start", params={"wait": True}).status_code == 200
        r = c.post("/api/remote/volume_up")
        assert r.status_code == 200 and r.json()["device"] == "amp"
