"""A held volume button must not build a backlog that keeps "pressing" after you let go."""

import asyncio

import pytest

from marquee.config import parse_config
from marquee.devices import DeviceManager
from marquee.events import EventBus

CONFIG = """
devices:
  - id: amp
    type: mock
"""


@pytest.fixture
async def amp():
    devices = DeviceManager(parse_config(CONFIG, env={}), EventBus())
    await devices.start()
    d = devices.drivers["amp"]
    sent = []
    real = d.execute

    async def slow(command, **args):          # an IR blaster: a few hundred ms per code
        await asyncio.sleep(0.25)
        sent.append(command)
        return await real(command, **args)

    d.execute = slow
    yield devices, sent
    await devices.stop()


async def test_presses_faster_than_the_device_are_dropped_not_queued(amp):
    devices, sent = amp
    results = await asyncio.gather(*(devices.execute("amp", "volume_up", interactive=True) for _ in range(12)))
    # one sending, one waiting; the other ten are dropped instead of trickling out for 3 s
    assert sent.count("volume_up") == 2
    assert sum(r["skipped"] for r in results) == 10


async def test_activity_steps_are_never_dropped(amp):
    devices, sent = amp
    await asyncio.gather(*(devices.execute("amp", "volume_up") for _ in range(4)))
    assert sent.count("volume_up") == 4


async def test_a_press_that_waited_too_long_is_dropped(amp):
    devices, sent = amp
    async with devices._locks["amp"]:          # e.g. a slow status poll holding the device
        task = asyncio.ensure_future(devices.execute("amp", "volume_down", interactive=True))
        await asyncio.sleep(1.7)
    r = await task
    assert r["skipped"] and "too long" in r["reason"] and sent == []
    # different commands don't block each other's slot
    a, b = await asyncio.gather(devices.execute("amp", "volume_up", interactive=True),
                                devices.execute("amp", "up", interactive=True))
    assert not a["skipped"] and not b["skipped"]
