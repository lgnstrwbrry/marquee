import asyncio

import pytest

from marquee.activities import ActivityEngine
from marquee.config import parse_config
from marquee.devices import DeviceManager
from marquee.events import EventBus

CONFIG = """
devices:
  - {id: projector, type: mock, warmup: 0.3, cooldown: 0.1, inputs: {hdmi1: HDMI1}, poll_interval: 0}
  - {id: avr, type: mock, inputs: {appletv: MPLAY, roku: BD}, poll_interval: 0}
  - {id: appletv, type: mock, poll_interval: 0}
  - {id: roku, type: mock, poll_interval: 0}
  - {id: lights, type: mock, poll_interval: 0}
  - {id: flaky, type: mock, fail_commands: [power_on], poll_interval: 0}
activities:
  - id: atv
    name: Apple TV
    start:
      - parallel:
          - {device: projector, command: power_on}
          - {device: avr, command: power_on}
          - {device: appletv, command: power_on}
      - {device: avr, command: set_input, args: {input: appletv}}
      - wait_for: {device: projector, key: power, equals: "on", timeout: 2, interval: 0.05}
      - {device: projector, command: set_input, args: {input: hdmi1}}
      - {device: lights, command: scene, args: {scene: movie}}
  - id: roku
    name: Roku
    start:
      - {device: avr, command: power_on}
      - {device: roku, command: power_on}
      - {device: avr, command: set_input, args: {input: roku}}
  - id: broken
    name: Broken
    start:
      - {device: avr, command: power_on}
      - {device: flaky, command: power_on, retries: 1, retry_delay: 0.01}
      - {device: lights, command: power_on}
  - id: tolerant
    name: Tolerant
    start:
      - {device: flaky, command: power_on, continue_on_error: true}
      - {device: lights, command: power_on}
  - id: slow
    name: Slow
    start:
      - {device: avr, command: power_on}
      - {delay: 5}
      - {device: lights, command: power_on}
  - id: timeout
    name: Timeout
    start:
      - wait_for: {device: roku, key: power, equals: "on", timeout: 0.2, interval: 0.05}
"""


@pytest.fixture
async def rig(tmp_path):
    cfg = parse_config(CONFIG, env={})
    bus = EventBus()
    devices = DeviceManager(cfg, bus)
    await devices.start()
    engine = ActivityEngine(cfg, devices, bus, tmp_path)
    yield engine, devices, bus, tmp_path
    await engine.cancel()
    await devices.stop()


def hist(devices, dev):
    return [c for c, _ in devices.drivers[dev].history]


async def test_start_sequence_runs_in_order_and_waits(rig):
    engine, devices, bus, _ = rig
    await (await engine.start("atv"))
    assert engine.status == "active" and engine.current == "atv"
    p = devices.drivers["projector"]
    assert p.state["power"] == "on" and p.state["input"] == "hdmi1"
    assert devices.drivers["avr"].state["input"] == "appletv"
    assert devices.drivers["lights"].state["scene"] == "movie"
    assert [s["status"] for s in engine.steps if "." not in s["index"]] == ["ok"] * 5


async def test_switching_keeps_shared_devices_and_turns_off_the_rest(rig):
    engine, devices, _, _ = rig
    await (await engine.start("atv"))
    await (await engine.start("roku"))
    assert engine.current == "roku" and engine.status == "active"
    assert devices.drivers["avr"].state["power"] == "on"
    assert hist(devices, "avr").count("power_off") == 0          # shared: never turned off
    assert hist(devices, "avr").count("power_on") == 1            # and not re-sent (already on)
    assert devices.drivers["appletv"].state["power"] == "off"
    assert devices.drivers["projector"].state["power"] in ("cooling", "off")
    assert devices.drivers["avr"].state["input"] == "roku"
    skipped = [s for s in engine.steps if s["status"] == "skipped"]
    assert any("already" in (s.get("reason") or "") for s in skipped)


async def test_stop_powers_off_in_reverse_order(rig):
    engine, devices, _, _ = rig
    await (await engine.start("roku"))
    await (await engine.stop())
    assert engine.status == "idle" and engine.current is None
    assert devices.drivers["avr"].state["power"] == "off"
    assert devices.drivers["roku"].state["power"] == "off"
    labels = [s["label"] for s in engine.steps]
    assert labels.index("roku: power off") < labels.index("avr: power off")


async def test_failure_with_retries_marks_error_and_halts(rig):
    engine, devices, _, _ = rig
    await (await engine.start("broken"))
    assert engine.status == "error"
    assert "simulated failure" in engine.error
    assert hist(devices, "flaky").count("power_on") == 2  # 1 + 1 retry
    assert "power_on" not in hist(devices, "lights")      # later steps not run


async def test_continue_on_error(rig):
    engine, devices, _, _ = rig
    await (await engine.start("tolerant"))
    assert engine.status == "active"
    assert devices.drivers["lights"].state["power"] == "on"
    assert engine.steps[0]["status"] == "failed"


async def test_new_activity_cancels_running_one(rig):
    engine, devices, _, _ = rig
    t = await engine.start("slow")
    await asyncio.sleep(0.05)
    await (await engine.start("roku"))
    assert t.cancelled()
    assert engine.current == "roku" and engine.status == "active"
    assert "power_on" not in hist(devices, "lights")


async def test_wait_for_timeout(rig):
    engine, _, _, _ = rig
    await (await engine.start("timeout"))
    assert engine.status == "error" and "timed out" in engine.error


async def test_all_off_and_state_persistence(rig):
    engine, devices, bus, tmp_path = rig
    await (await engine.start("roku"))
    engine2 = ActivityEngine(engine.config, devices, bus, tmp_path)
    engine2.load_state()
    assert engine2.current == "roku" and engine2.status == "active"
    await (await engine.all_off())
    assert all(d.state["power"] in ("off", "cooling") for d in devices.drivers.values())
    engine3 = ActivityEngine(engine.config, devices, bus, tmp_path)
    engine3.load_state()
    assert engine3.current is None


async def test_progress_events_are_published(rig):
    engine, _, bus, _ = rig
    q = bus.subscribe()
    await (await engine.start("roku"))
    events = []
    while not q.empty():
        events.append(q.get_nowait())
    statuses = [e["status"] for e in events if e["type"] == "activity_status"]
    assert statuses[0] == "starting" and statuses[-1] == "active"
    assert any(e["type"] == "step" and e["status"] == "ok" for e in events)
    assert any(e["type"] == "device_state" for e in events)
