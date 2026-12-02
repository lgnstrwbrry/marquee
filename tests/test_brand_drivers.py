"""Brand drivers against fake devices that speak each protocol."""

import asyncio
import hashlib
import json
import re
from types import SimpleNamespace

import httpx
import pytest

from marquee.config import DeviceConfig
from marquee.drivers import DriverError, get_driver_class


def make(type_: str, **opts):
    return get_driver_class(type_)(DeviceConfig(id="dev", type=type_, **opts))


class LineServer:
    """Fake TCP device: ``handler(line) -> list[str] replies``; one command per connection or persistent."""

    def __init__(self, handler, sep=b"\r", out_sep="\r", greeting=None):
        self.handler, self.sep, self.out_sep, self.greeting = handler, sep, out_sep, greeting
        self.lines: list[str] = []

    async def __aenter__(self):
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *a):
        self.server.close()
        await self.server.wait_closed()

    async def _handle(self, reader, writer):
        if self.greeting:
            writer.write(self.greeting.encode())
        buf = b""
        try:
            while True:
                chunk = await reader.read(1024)
                if not chunk:
                    break
                buf += chunk
                parts = re.split(b"[" + re.escape(self.sep) + b"]", buf)
                buf = parts.pop()
                for raw in parts:
                    line = raw.decode().strip()
                    if not line:
                        continue
                    self.lines.append(line)
                    for out in self.handler(line):
                        writer.write((out + self.out_sep).encode())
                await writer.drain()
        except ConnectionError:
            pass
        writer.close()


# --- projectors ------------------------------------------------------------------

async def test_epson_escvpnet():
    state = {"PWR": "04", "SOURCE": "30"}

    async def handle(reader, writer):
        hdr = await reader.readexactly(16)
        assert hdr[:10] == b"ESC/VP.net"
        writer.write(b"ESC/VP.net\x10\x03\x00\x00\x20\x00")
        line = (await reader.readuntil(b"\r")).decode().strip()
        if line.endswith("?"):
            key = line[:-1]
            writer.write(f"{key}={state[key]}\r:".encode())
        else:
            k, v = line.split(" ")
            state[k] = {"ON": "01", "OFF": "04"}.get(v, v)
            writer.write(b":")
        await writer.drain()
        writer.close()

    srv = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    try:
        d = make("epson", host="127.0.0.1", port=port, inputs={"hdmi2": "A0"})
        await d.refresh()
        assert d.state["power"] == "off"
        await d.execute("power_on")
        assert state["PWR"] == "01" and d.state["power"] == "warming"
        await d.execute("set_input", input="hdmi2")
        assert state["SOURCE"] == "A0"
    finally:
        srv.close()


async def test_sony_adcp_with_auth():
    state = {"power": "standby"}

    async def handle(reader, writer):
        writer.write(b"a1b2c3d4\r\n")
        auth = (await reader.readline()).decode().strip()
        if auth != hashlib.sha256(b"a1b2c3d4Projector").hexdigest():
            writer.write(b"err_auth\r\n"); writer.close(); return
        writer.write(b"ok\r\n")
        line = (await reader.readline()).decode().strip()
        if line == "power_status ?":
            writer.write(f'"{state["power"]}"\r\n'.encode())
        elif line.startswith("power "):
            state["power"] = "startup" if '"on"' in line else "cooling1"
            writer.write(b"ok\r\n")
        else:
            writer.write(b"err_cmd\r\n")
        await writer.drain()
        writer.close()

    srv = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    try:
        d = make("sony_projector", host="127.0.0.1", port=port)
        await d.refresh()
        assert d.state["power"] == "off"
        await d.execute("power_on")
        await d.refresh()
        assert d.state["power"] == "warming"
        with pytest.raises(DriverError, match="err_cmd"):
            await d.execute("raw", command="bogus")
    finally:
        srv.close()


async def test_benq_rs232_over_lan():
    st = {"pow": "OFF", "sour": "HDMI"}

    def h(line):
        body = line.strip("*#")
        k, _, v = body.partition("=")
        if v == "?":
            return [line, f"*{k.upper()}={st[k]}#"]
        st[k] = v.upper()
        return [line, f"*{k.upper()}={v.upper()}#"]

    async with LineServer(h) as s:
        d = make("benq", host="127.0.0.1", port=s.port, inputs={"hdmi2": "hdmi2"})
        await d.refresh()
        assert d.state["power"] == "off"
        await d.execute("power_on")
        await d.execute("set_input", input="hdmi2")
        assert st == {"pow": "ON", "sour": "HDMI2"}


async def test_optoma():
    st = {"pow": "0"}

    def h(line):
        if line == "~00124 1":
            return [f"Ok{st['pow']}"]
        if line.startswith("~0000 "):
            st["pow"] = line[-1]
            return ["P"]
        return ["F"]

    async with LineServer(h) as s:
        d = make("optoma", host="127.0.0.1", port=s.port)
        await d.refresh()
        assert d.state["power"] == "off"
        await d.execute("power_on")
        await d.refresh()
        assert d.state["power"] == "on"
        with pytest.raises(DriverError):
            await d.execute("raw", code="99", value="1")


# --- receivers -------------------------------------------------------------------

async def test_anthem():
    st = {"Z1POW": "0", "Z1VOL": "-40.0", "Z1MUT": "0", "Z1INP": "2"}

    def h(line):
        m = re.match(r"(Z1[A-Z]{3})(.*)", line)
        if not m:
            return [f"!I{line}"]
        k, v = m.groups()
        if v == "?":
            return [f"{k}{st[k]}"]
        st[k] = v
        return [f"{k}{v}"]

    async with LineServer(h, sep=b";", out_sep=";") as s:
        d = make("anthem", host="127.0.0.1", port=s.port, max_volume=-20, inputs={"appletv": "3"})
        await d.refresh()
        assert d.state["power"] == "off"
        await d.execute("power_on")
        await d.refresh()
        assert d.state["volume"] == -40.0
        await d.execute("volume_up")
        assert st["Z1VOL"] == "-39.5"
        await d.execute("set_volume", level=0)  # clamped to max -20
        assert st["Z1VOL"] == "-20.0"
        await d.execute("set_input", input="appletv")
        assert st["Z1INP"] == "3"


async def test_nad():
    st = {"Power": "Off", "Volume": "-40", "Mute": "Off", "Source": "1"}

    def h(line):
        m = re.match(r"Main\.(\w+)([?=+\-])(.*)", line)
        k, op, v = m.groups()
        if op == "=":
            st[k] = v
        elif op in "+-":
            st[k] = str(float(st[k]) + (0.5 if op == "+" else -0.5))
        return [f"Main.{k}={st[k]}"]

    async with LineServer(h) as s:
        d = make("nad", host="127.0.0.1", port=s.port)
        await d.execute("power_on")
        await d.refresh()
        assert d.state["power"] == "on" and d.state["volume"] == -40
        await d.execute("volume_up")
        assert d.state["volume"] == -39.5


async def test_yamaha():
    st = {"power": "standby", "volume": 60, "mute": False, "input": "hdmi1", "response_code": 0}
    calls = []

    def handler(req):
        path = req.url.path.rsplit("/", 1)[-1]
        calls.append((path, dict(req.url.params)))
        p = dict(req.url.params)
        if path == "setPower":
            st["power"] = p["power"]
        elif path == "setInput":
            st["input"] = p["input"]
        elif path == "setVolume" and p["volume"].isdigit():
            st["volume"] = int(p["volume"])
        return httpx.Response(200, json=st if path == "getStatus" else {"response_code": 0})

    d = make("yamaha", host="avr", max_volume=100, inputs={"appletv": "hdmi2"})
    d.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    await d.refresh()
    assert d.state["power"] == "off"
    await d.execute("power_on")
    await d.execute("set_input", input="appletv")
    await d.execute("set_volume", level=150)
    await d.refresh()
    assert d.state["power"] == "on" and d.state["input"] == "appletv" and d.state["volume"] == 100
    await d.execute("volume_up")
    assert calls[-1] == ("setVolume", {"volume": "up", "step": "1"})


# --- TVs -----------------------------------------------------------------------

async def test_bravia():
    st = {"status": "standby"}
    seen = []

    def handler(req):
        if req.url.path.endswith("IRCC"):
            seen.append(re.search(r"<IRCCCode>(.*)</IRCCCode>", req.content.decode()).group(1))
            return httpx.Response(200)
        assert req.headers["X-Auth-PSK"] == "0000"
        body = json.loads(req.content)
        m = body["method"]
        if m == "getPowerStatus":
            return httpx.Response(200, json={"result": [st], "id": 1})
        if m == "setPowerStatus":
            st["status"] = "active" if body["params"][0]["status"] else "standby"
            return httpx.Response(200, json={"result": [], "id": 1})
        if m == "getRemoteControllerInfo":
            return httpx.Response(200, json={"result": [{"bundled": True}, [{"name": "Confirm", "value": "XYZ="}]], "id": 1})
        if m == "getVolumeInformation":
            return httpx.Response(200, json={"result": [[{"target": "speaker", "volume": 12, "mute": False}]], "id": 1})
        if m == "getPlayingContentInfo":
            return httpx.Response(200, json={"result": [{"uri": "extInput:hdmi?port=2"}], "id": 1})
        return httpx.Response(200, json={"result": [], "id": 1})

    d = make("sony_bravia", host="tv", psk="0000", inputs={"avr": "extInput:hdmi?port=2"})
    d.client = httpx.AsyncClient(transport=httpx.MockTransport(handler), headers={"X-Auth-PSK": "0000"})
    await d.execute("power_on")
    await d.refresh()
    assert d.state["power"] == "on" and d.state["input"] == "avr" and d.state["volume"] == 12
    await d.execute("select")
    assert seen == ["XYZ="]  # code learned from the TV, not the fallback table


async def test_samsung_power_off_sends_key_only_when_on():
    d = make("samsung", host="tv")
    sent = []

    async def fake_ws(payloads, wait_token=0):
        sent.extend(p["params"]["DataOfCmd"] for p in payloads)

    d._ws = fake_ws
    d.client = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json={"device": {"PowerState": "standby"}})))
    await d.execute("power_off")
    assert sent == []
    d.client = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json={"device": {"PowerState": "on"}})))
    await d.execute("power_off")
    await d.execute("select")
    assert sent == ["KEY_POWER", "KEY_ENTER"]


# --- players ---------------------------------------------------------------------

async def test_oppo():
    st = {"pw": "OFF"}

    def h(line):
        code = line.lstrip("#")
        if code == "QPW":
            return ["@UPW 0", f"@OK {st['pw']}"]  # unsolicited verbose line first
        if code == "PON":
            st["pw"] = "ON"; return ["@OK ON"]
        if code == "QPL":
            return ["@OK PLAY"]
        if code == "QEL":
            return ["@OK 01:02:03"]
        if code in ("NUP", "SEL"):
            return ["@OK"]
        return ["@ER INVALID"]

    async with LineServer(h) as s:
        d = make("oppo", host="127.0.0.1", port=s.port)
        await d.refresh()
        assert d.state["power"] == "off"
        await d.execute("power_on")
        await d.refresh()
        assert d.state["media_state"] == "playing" and d.state["media_position"] == 3723
        await d.execute("up")
        with pytest.raises(DriverError, match="INVALID"):
            await d.execute("raw", code="XXX")


async def test_kodi():
    calls = []

    def handler(req):
        b = json.loads(req.content)
        calls.append(b["method"])
        res = {
            "Application.GetProperties": {"volume": 70, "muted": False},
            "Player.GetActivePlayers": [{"playerid": 1}],
            "Player.GetProperties": {"time": {"hours": 0, "minutes": 1, "seconds": 5}, "totaltime": {"hours": 1, "minutes": 0, "seconds": 0}, "speed": 1},
            "Player.GetItem": {"item": {"title": "Dune", "showtitle": "", "season": -1}},
        }.get(b["method"], "OK")
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": b["id"], "result": res})

    d = make("kodi", host="kodi")
    d.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    await d.refresh()
    assert d.state["media_title"] == "Dune" and d.state["media_position"] == 65 and d.state["media_duration"] == 3600
    await d.execute("play_pause")
    await d.execute("up")
    await d.execute("text_send", text="dune")
    assert calls[-4:] == ["Player.GetActivePlayers", "Player.PlayPause", "Input.Up", "Input.SendText"]


def _panasonic_fake(status="08", pos="2077", nonce="NONCE123"):
    log = []

    def handler(req):
        assert req.headers["User-Agent"] == "MEI-LAN-REMOTE-CALL"
        if req.url.path == "/cgi-bin/get_nonce.cgi":
            log.append(("nonce", None))
            return httpx.Response(200, text=nonce + "\r\n")
        form = dict(x.split("=", 1) for x in req.content.decode().split("&"))
        cmd = next(k[:-2] for k in form if k.endswith(".x"))
        log.append((cmd, form))
        if cmd == "cCMD_REVIEW":
            return httpx.Response(200, text=f'00, "", 1\r\nF,,,{status},00,,8,,,,1,000:00,,05:10,F,FF:FF,0000,0000,0000,0000\r\n')
        if cmd == "cCMD_PST":
            return httpx.Response(200, text=f'00,"",1\r\n1,{pos},0,00000000\r\n')
        return httpx.Response(200, text='00, "", 1\r\n')

    return handler, log


async def test_panasonic_bd_authenticated():
    key = "A1B2C3D4E5F60718293A4B5C6D7E8F90"
    handler, log = _panasonic_fake()
    d = make("panasonic_bd", host="bd", player_key=key)
    d.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    await d.refresh()
    assert d.state["player_status"] == "playing" and d.state["power"] == "on" and d.state["media_position"] == 2077
    review = next(f for c, f in log if c == "cCMD_REVIEW")
    pst = next(f for c, f in log if c == "cCMD_PST")
    assert "cAUTH_VALUE" in review and "cAUTH_VALUE" not in pst  # status is signed, position isn't
    await d.execute("pause")
    form = log[-1][1]
    assert "cCMD_RC_PAUSE.x" in form and form["cAUTH_FORM"] == key[:2]
    assert form["cAUTH_VALUE"] == hashlib.sha256((key + "NONCE123").encode()).hexdigest().upper()
    assert d.state["player_status"] == "paused"  # optimistic until the next poll
    await d.execute("digit_5")
    await d.execute("info")
    assert [c for c, _ in log if c.startswith("cCMD_RC")][-2:] == ["cCMD_RC_D5", "cCMD_RC_DSPSEL"]


@pytest.mark.parametrize("mode,key,expected", [
    ("2", "ABCDEFGHIJKLMNOPQRSTUVWXYZ012345", "AB"),
    ("3", "ABCDEFGHIJKLMNOPQRSTUVWXYZ012345", "ABC"),
    ("auto", "ABCDEFGHIJKLMNOPQRSTUVWXYZ013456", "ABC"),   # openHAB rule: no '2' -> 3 chars
    ("auto", "ABCDEFGHIJKLMNOPQRSTUVWXYZ012345", "AB"),
])
async def test_panasonic_bd_auth_form(mode, key, expected):
    handler, log = _panasonic_fake()
    d = make("panasonic_bd", host="bd", player_key=key, auth_form_length=mode)
    d.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    await d.execute("stop")
    assert log[-1][1]["cAUTH_FORM"] == expected


async def test_panasonic_bd_unauthenticated_and_standby():
    handler, log = _panasonic_fake(status="07")
    d = make("panasonic_bd", host="bd")   # modified firmware: no key
    d.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    await d.refresh()
    assert d.state["power"] == "off" and ("nonce", None) not in log
    assert not any("cCMD_PST" == c for c, _ in log)  # no position poll when off
    with pytest.raises(DriverError, match="32 characters"):
        make("panasonic_bd", host="bd", player_key="short")

    def down(req):
        raise httpx.ConnectError("no route")

    d.client = httpx.AsyncClient(transport=httpx.MockTransport(down))
    with pytest.raises(DriverError):
        await d.refresh()
    assert d.state["power"] == "off" and d.state["online"] is False  # Eco Standby looks like off


async def test_androidtv_with_fake_remote(tmp_path):
    class FakeRemote:
        is_on, current_app = False, "com.google.android.tvlauncher"

        def __init__(self): self.keys, self.links, self.text = [], [], []
        def send_key_command(self, k): self.keys.append(k)
        def send_launch_app_command(self, a): self.links.append(a)
        def send_text(self, t): self.text.append(t)

    d = make("androidtv", host="shield")
    d.storage = tmp_path
    fake = FakeRemote()

    async def conn():
        return fake

    d._connect = conn
    await d.execute("power_on")
    await d.execute("select")
    await d.execute("launch_app", app="Netflix")
    await d.execute("text_send", text="dune")
    assert fake.keys == ["POWER", "DPAD_CENTER"] and fake.links == ["https://www.netflix.com/title"] and fake.text == ["dune"]


async def test_firetv_with_fake_shell(tmp_path):
    d = make("firetv", host="fire")
    d.storage = tmp_path
    cmds = []

    async def shell(cmd, auth_timeout=10):
        cmds.append(cmd)
        return "mWakefulness=Asleep" if "dumpsys" in cmd else ""

    d._shell = shell
    await d.refresh()
    assert d.state["power"] == "off"
    await d.execute("power_on")
    await d.execute("home")
    await d.execute("launch_app", app="Plex")
    with pytest.raises(DriverError):
        await d.execute("launch_app", app="x; rm -rf /")
    assert cmds[1:] == ["input keyevent 224", "input keyevent 3", "monkey -p com.plexapp.android -c android.intent.category.LAUNCHER 1"]


def test_every_driver_has_a_schema():
    from marquee.drivers import BUILTIN

    for t in BUILTIN:
        cls = get_driver_class(t)
        sch = cls.schema()
        assert sch["description"], t
        if t not in ("mock", "bluetooth", "govee", "generic_tcp", "generic_http", "broadlink_ir", "globalcache_ir"):
            assert any(f["key"] == "host" for f in sch["options"]), t
