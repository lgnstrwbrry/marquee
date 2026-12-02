"""Apple TV driver against a simulated pyatv device (pairing, push updates, touch, keyboard, artwork)."""

from types import SimpleNamespace

import pyatv
import pytest
from pyatv.const import DeviceState, KeyboardFocusState, PowerState, Protocol

from marquee.config import DeviceConfig
from marquee.drivers import DriverError
from marquee.drivers.appletv import AppleTVDriver


class Rec:
    def __init__(self, log, prefix):
        self.log, self.prefix = log, prefix

    def __getattr__(self, name):
        async def call(*a, **k):
            self.log.append((self.prefix + "." + name, a))
        return call


class FakeATV:
    def __init__(self):
        self.log = []
        self.remote_control = Rec(self.log, "rc")
        self.touch = Rec(self.log, "touch")
        self.keyboard = Rec(self.log, "kb")
        self.keyboard.text_focus_state = KeyboardFocusState.Unfocused
        self.power = Rec(self.log, "power")
        self.power.power_state = PowerState.On
        self.push_updater = SimpleNamespace(listener=None, start=lambda: self.log.append(("push.start", ())))
        self.listener = None
        self.metadata = SimpleNamespace(app=SimpleNamespace(name="Netflix"), playing=self._playing, artwork=self._artwork)
        self.apps = SimpleNamespace(app_list=self._apps, launch_app=Rec(self.log, "apps").launch_app)

    async def _playing(self):
        return playing("Dune", DeviceState.Playing, 120)

    async def _artwork(self, width=None, height=None):
        return SimpleNamespace(bytes=b"JPEGDATA", mimetype="image/jpeg")

    async def _apps(self):
        return [SimpleNamespace(identifier="com.netflix.Netflix", name="Netflix"),
                SimpleNamespace(identifier="com.apple.TVWatchList", name="TV")]

    def close(self):
        pass


def playing(title, state, pos):
    return SimpleNamespace(title=title, device_state=state, position=pos, total_time=9000, series_name=None,
                           artist=None, album=None, season_number=None, episode_number=None, hash="h-" + str(title))


class FakeConf:
    def __init__(self):
        self.creds = {}

    def set_credentials(self, proto, c):
        self.creds[proto] = c

    def get_service(self, proto):
        return object() if proto in (Protocol.Companion, Protocol.AirPlay) else None


@pytest.fixture
def atv(monkeypatch, tmp_path):
    fake, conf = FakeATV(), FakeConf()

    async def scan(loop, hosts=None, timeout=5):
        return [conf]

    async def connect(c, loop):
        return fake

    class Handler:
        def __init__(self, proto):
            self.proto, self.has_paired, self._pin = proto, False, None
            self.service = SimpleNamespace(credentials=None)

        async def begin(self): pass
        def pin(self, p): self._pin = p
        async def finish(self):
            self.has_paired = self._pin == "1234"
            self.service.credentials = f"creds-{self.proto.name}"
        async def close(self): pass

    async def pair(c, proto, loop, **k):
        return Handler(proto)

    monkeypatch.setattr(pyatv, "scan", scan)
    monkeypatch.setattr(pyatv, "connect", connect)
    monkeypatch.setattr(pyatv, "pair", pair)
    d = AppleTVDriver(DeviceConfig(id="atv", type="appletv", host="10.0.0.5"))
    d.storage = tmp_path
    return d, fake, conf


async def test_pairing_flow_stores_credentials(atv):
    d, fake, conf = atv
    r = await d.pair_start()
    assert r["needs_code"] and "Companion" in r["message"]
    with pytest.raises(DriverError, match="wrong PIN"):
        await d.pair_finish("0000")
    r = await d.pair_start()
    r = await d.pair_finish("1234")
    assert r["needs_code"] and "AirPlay" in r["message"]
    r = await d.pair_finish("1234")
    assert r["done"]
    assert d.load_credential("companion") == "creds-Companion" and d.load_credential("airplay") == "creds-AirPlay"
    await d.refresh()  # reconnects using the stored credentials
    assert conf.creds == {Protocol.Companion: "creds-Companion", Protocol.AirPlay: "creds-AirPlay"}


async def test_push_updates_now_playing_and_keyboard(atv):
    d, fake, _ = atv
    await d.refresh()
    assert d.state["power"] == "on" and d.state["media_title"] == "Dune" and d.state["media_app"] == "Netflix"
    assert ("push.start", ()) in fake.log
    lst = fake.push_updater.listener
    lst.playstatus_update(None, playing("Arrival", DeviceState.Paused, 30))
    assert d.state["media_title"] == "Arrival" and d.state["media_state"] == "paused" and d.state["media_position"] == 30
    lst.focusstate_update(KeyboardFocusState.Unfocused, KeyboardFocusState.Focused)
    assert d.state["keyboard_focused"] is True
    lst.powerstate_update(PowerState.On, PowerState.Off)
    assert d.state["power"] == "off"
    art = await d.artwork()
    assert art == (b"JPEGDATA", "image/jpeg")
    lst.connection_lost(Exception("gone"))
    assert d.state["online"] is False


async def test_remote_commands(atv):
    d, fake, _ = atv
    await d.execute("swipe", direction="up", distance=1.0)
    await d.execute("select")
    await d.execute("back")
    await d.execute("control_center")
    await d.execute("text_set", text="dune")
    await d.execute("set_position", position=600)
    await d.execute("skip_forward")
    names = [n for n, _ in fake.log if not n.startswith("push")]
    assert names == ["touch.swipe", "rc.select", "rc.menu", "rc.control_center", "kb.text_set", "rc.set_position", "rc.skip_forward"]
    assert dict(fake.log)["touch.swipe"][:4] == (500, 700, 500, 300)
    apps = await d.apps()
    assert [a["name"] for a in apps] == ["Netflix", "TV"]
    caps = d.describe()["capabilities"]
    assert {"touchpad", "keyboard", "now_playing", "apps"} <= set(caps) and d.describe()["supports_pairing"]
