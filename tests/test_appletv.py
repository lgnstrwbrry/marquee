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


# -- pairing failures: every pyatv error must come back as a readable message, never a 500 --------

def _failing_pair(monkeypatch, exc, closed):
    class Bad:
        service = SimpleNamespace(credentials=None)

        async def begin(self):
            raise exc

        async def close(self):
            closed.append(True)

    async def pair(c, proto, loop, **k):
        return Bad()

    monkeypatch.setattr(pyatv, "pair", pair)


async def test_pairing_error_from_pyatv_is_explained(atv, monkeypatch):
    d, _, _ = atv
    closed = []
    _failing_pair(monkeypatch, pyatv.exceptions.PairingError("pair setup failed"), closed)
    with pytest.raises(DriverError, match="Companion pairing failed: pair setup failed"):
        await d.pair_start()
    assert closed == [True]  # the half-open pairing connection is closed
    with pytest.raises(DriverError, match="start pairing first"):
        await d.pair_finish("1234")


@pytest.mark.parametrize("exc", [ConnectionRefusedError(111, "Connection refused"),
                                 pyatv.exceptions.ConnectionFailedError("[Errno 113] No route to host")])
async def test_pairing_connection_failure_is_explained(atv, monkeypatch, exc):
    d, _, _ = atv
    _failing_pair(monkeypatch, exc, [])
    with pytest.raises(DriverError, match="couldn't connect to the Apple TV"):
        await d.pair_start()


async def test_airplay_pairing_failure_points_to_allow_access(atv, monkeypatch):
    d, _, conf = atv
    req = {Protocol.AirPlay: SimpleNamespace(pairing=pyatv.const.PairingRequirement.Mandatory)}
    monkeypatch.setattr(conf, "get_service", lambda p: req.get(p))
    _failing_pair(monkeypatch, pyatv.exceptions.PairingError("access denied"), [])
    with pytest.raises(DriverError, match="Allow Access"):
        await d.pair_start()


async def test_pairing_respects_pairing_requirements(atv, monkeypatch):
    d, _, conf = atv
    PR = pyatv.const.PairingRequirement
    services = {Protocol.Companion: SimpleNamespace(pairing=PR.Mandatory), Protocol.AirPlay: SimpleNamespace(pairing=PR.NotNeeded)}
    monkeypatch.setattr(conf, "get_service", lambda p: services.get(p))
    r = await d.pair_start()
    assert "Companion, step 1 of 1" in r["message"]
    assert (await d.pair_finish("1234"))["done"]

    services = {Protocol.Companion: SimpleNamespace(pairing=PR.Disabled), Protocol.AirPlay: SimpleNamespace(pairing=PR.Disabled)}
    with pytest.raises(DriverError, match="pairing turned off for Companion and AirPlay.*Allow Access"):
        await d.pair_start()

    services = {Protocol.Companion: SimpleNamespace(pairing=PR.Unsupported), Protocol.AirPlay: SimpleNamespace(pairing=PR.NotNeeded)}
    assert (await d.pair_start())["done"]  # nothing to pair is not an error


async def test_pin_must_be_four_digits_and_polling_pauses_while_pairing(atv):
    d, fake, _ = atv
    await d.pair_start()
    with pytest.raises(DriverError, match="4-digit PIN"):
        await d.pair_finish("12a4")
    fake.log.clear()
    await d.refresh()
    assert fake.log == []  # no connection attempts while the PIN is on screen
    assert (await d.pair_finish("1234"))["needs_code"]  # still in the same pairing session


def test_unexpected_api_errors_are_described(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from marquee.api import create_app
    from marquee.drivers.mock import MockDriver

    async def boom(self):
        raise RuntimeError("socket went away")

    monkeypatch.setattr(MockDriver, "supports_pairing", True, raising=False)
    monkeypatch.setattr(MockDriver, "pair_start", boom)
    cfg = tmp_path / "config.yaml"
    cfg.write_text(f'server: {{data_dir: "{tmp_path / "data"}"}}\ndevices: [{{id: m, type: mock}}]\nactivities: []\n')
    with TestClient(create_app(cfg), raise_server_exceptions=False) as c:
        r = c.post("/api/devices/m/pair/start")
    assert r.status_code == 500
    assert r.json()["detail"] == "Unexpected error: RuntimeError: socket went away"


async def test_backoff_from_apple_tv_says_how_long_to_wait(atv, monkeypatch):
    d, _, _ = atv
    _failing_pair(monkeypatch, pyatv.exceptions.PairingError("Error=BackOff, BackOff=12s, SeqNo=M2"), [])
    with pytest.raises(DriverError) as ei:
        await d.pair_start()
    msg = str(ei.value)
    assert "holding off pairing for 12 seconds" in msg and "Wait about 30 seconds" in msg
    assert not msg.endswith(".")  # the UI adds the full stop


def test_pyatv_pairing_crypto_works_with_installed_srptools():
    """Runs pyatv's real PIN-pairing math (not a fake) against the installed srptools.

    srptools 2.0 made SRPClientSession's ``private`` keyword-only; pyatv 0.18 passes it
    positionally, so pairing died with a TypeError right after the PIN was entered.
    """
    from pyatv.auth.hap_srp import SRPAuthHandler
    from pyatv.protocols.airplay.srp import LegacySRPAuthHandler, new_credentials
    from srptools import SRPContext, SRPServerSession, constants

    hap = SRPAuthHandler()
    hap.initialize()
    hap.step1("1234")  # Companion + AirPlay 2: the TypeError was raised here
    ctx = SRPContext("Pair-Setup", "1234", prime=constants.PRIME_3072, generator=constants.PRIME_3072_GEN,
                     hash_func=__import__("hashlib").sha512)
    _, verifier, salt = ctx.get_user_data_triplet()  # what the Apple TV holds for this PIN (hex strings)
    server = SRPServerSession(ctx, verifier)
    pub, proof = hap.step2(bytes.fromhex(server.public), bytes.fromhex(salt))
    assert 380 <= len(pub) <= 384 and len(proof) == 64  # big-endian number: a leading zero byte drops

    legacy = LegacySRPAuthHandler(new_credentials())
    legacy.initialize()
    legacy.step1("pyatv", "1234")  # legacy AirPlay pairing uses the same session class


# -- what's playing: never missing without saying why ---------------------------------------------

async def test_says_why_now_playing_is_missing_until_airplay_is_paired(atv):
    d, _, _ = atv
    d.save_credential("companion", "c")
    await d.refresh()
    assert "enter both PINs" in d.state["media_note"]
    d.save_credential("airplay", "a")
    d._drop()
    await d.refresh()
    assert d.state["media_note"] is None


async def test_refused_airplay_pairing_keeps_the_remote_working(atv, monkeypatch):
    d, fake, _ = atv
    for p in ("companion", "airplay"):
        d.save_credential(p, p)
    confs = []

    async def scan(loop, hosts=None, timeout=5):
        confs.append(FakeConf())
        return [confs[-1]]

    async def connect(c, loop):
        if Protocol.AirPlay in c.creds:
            raise pyatv.exceptions.ProtocolError("Failed to set up remote control channel")
        return fake

    monkeypatch.setattr(pyatv, "scan", scan)
    monkeypatch.setattr(pyatv, "connect", connect)
    await d.execute("select")
    assert ("rc.select", ()) in fake.log and "refused" in d.state["media_note"]


async def test_app_that_gives_no_title_still_shows(atv):
    d, fake, _ = atv
    await d.refresh()
    fake.push_updater.listener.playstatus_update(None, playing(None, DeviceState.Playing, 5))
    assert d.state["media_title"] == "Netflix" and d.state["media_app"] is None
    fake.push_updater.listener.playstatus_update(None, playing(None, DeviceState.Idle, None))
    assert d.state["media_title"] is None


async def test_late_goodbye_from_an_old_connection_is_ignored(atv, monkeypatch):
    d, fake, _ = atv
    await d.refresh()
    old = fake.push_updater.listener
    d._drop()
    new = FakeATV()

    async def connect(c, loop):
        return new

    monkeypatch.setattr(pyatv, "connect", connect)
    await d.refresh()
    old.connection_closed()
    old.connection_lost(Exception("late"))
    assert d._atv is new and d.state["online"] is True


async def test_airplay_is_paired_even_when_open_to_everyone(atv, monkeypatch):
    d, _, conf = atv
    PR = pyatv.const.PairingRequirement
    services = {Protocol.Companion: SimpleNamespace(pairing=PR.Mandatory, properties={}),
                Protocol.AirPlay: SimpleNamespace(pairing=PR.NotNeeded, properties={"model": "AppleTV14,1"})}
    monkeypatch.setattr(conf, "get_service", lambda p: services.get(p))
    assert "step 1 of 2" in (await d.pair_start())["message"]
    assert "what's playing" in (await d.pair_finish("1234"))["message"]
    services[Protocol.AirPlay].pairing = PR.Unsupported
    await d.pair_start()
    r = await d.pair_finish("1234")
    assert r["done"] and "Allow Access" in r["message"]


async def test_abandoned_pin_prompt_does_not_stop_polling(atv, monkeypatch):
    d, fake, _ = atv
    await d.pair_start()
    d._pairing["since"] -= 1000
    await d.refresh()
    assert d._pairing is None and d.state["online"] is True


async def test_airplay_pin_request_carries_our_name():
    """Against the real pyatv: without X-Apple-Client-Name, newer tvOS never shows the PIN."""
    import asyncio

    from pyatv.auth import hap_tlv8
    from pyatv.conf import AppleTV, ManualService

    from marquee.drivers.appletv import _name_airplay_pairing

    seen = []

    async def serve(reader, writer):
        try:
            while head := await reader.readuntil(b"\r\n\r\n"):
                lines = head.decode().split("\r\n")
                hdr = {k.lower(): v for k, v in (x.split(": ", 1) for x in lines[1:] if ": " in x)}
                await reader.readexactly(int(hdr.get("content-length", 0)))
                seen.append((lines[0].split()[1], hdr.get("x-apple-client-name")))
                body = b"" if "pin-start" in lines[0] else hap_tlv8.write_tlv(
                    {hap_tlv8.TlvValue.Salt: b"s" * 16, hap_tlv8.TlvValue.PublicKey: b"k" * 384})
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n"
                             b"Content-Type: application/octet-stream\r\n\r\n" % len(body) + body)
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    conf = AppleTV("127.0.0.1", "TV")
    conf.add_service(ManualService("id", Protocol.AirPlay, server.sockets[0].getsockname()[1],
                                   {"features": "0x4A7FCA00,0xBC356BD0", "model": "AppleTV14,1"}))
    _name_airplay_pairing()
    _name_airplay_pairing()  # safe to repeat
    handler = await pyatv.pair(conf, Protocol.AirPlay, asyncio.get_running_loop(), name="Marquee")
    try:
        await handler.begin()
    finally:
        await handler.close()
        server.close()
    assert seen == [("/pair-pin-start", "Marquee"), ("/pair-setup", "Marquee")]
