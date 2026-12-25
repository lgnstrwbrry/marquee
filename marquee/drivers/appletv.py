"""Apple TV driver using pyatv (Companion + AirPlay protocols).

Gives the Remote screen what the iOS Remote app has: touchpad swipes, the
TV/Home and Menu buttons (with hold for Control Center), text entry when the
Apple TV shows a keyboard, Now Playing with artwork and scrubbing, and an app
launcher. State is pushed from the Apple TV, not polled.

Pairing is done in the app (Settings > device > Pair): enter the PIN shown on
the TV, once for Companion and once for AirPlay. Credentials are stored in the
device's private data folder. You can also paste credentials from
``atvremote ... pair`` into the options instead.

Config::

    - id: appletv
      type: appletv
      host: 192.168.1.80
      apps: {netflix: com.netflix.Netflix}     # optional shortcuts
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any

from .base import Driver, DriverError

_REMOTE = {
    "play": "play", "pause": "pause", "play_pause": "play_pause", "stop": "stop",
    "next": "next", "previous": "previous",
    "up": "up", "down": "down", "left": "left", "right": "right",
    "select": "select", "back": "menu", "menu": "menu", "home": "home",
    "top_menu": "top_menu", "control_center": "control_center", "home_hold": "home_hold",
    "screensaver": "screensaver", "channel_up": "channel_up", "channel_down": "channel_down", "guide": "guide",
}
_SWIPES = {  # finger movement on a 0..1000 touch surface
    "up": (500, 700, 500, 300), "down": (500, 300, 500, 700),
    "left": (700, 500, 300, 500), "right": (300, 500, 700, 500),
}
_PAIR_PROTOCOLS = ("Companion", "AirPlay")
_PAIR_HINT = {
    "AirPlay": "On the Apple TV open Settings > AirPlay and HomeKit > Allow Access, choose "
               "'Anyone on the Same Network' or 'Everyone' (with Require Password off), then pair again",
    "Companion": "Make sure the Apple TV is awake and not showing another pairing prompt, then try again",
    "any": "Make sure the Apple TV is awake and on the same network, then try again",
}


_NOTE_UNPAIRED = ("Marquee can control this Apple TV but can't see what's playing. That needs a second pairing "
                  "(AirPlay): pair again and enter both PINs.")
_NOTE_REFUSED = ("Marquee can control this Apple TV but can't see what's playing, because the Apple TV refused the "
                 "AirPlay pairing. Pair again and enter both PINs.")
_PAIR_TIMEOUT = 180  # seconds a PIN prompt may stay unanswered before normal polling resumes


class _NamedHttp:
    """Adds our name to AirPlay pairing requests. Newer tvOS (26.4 and later) accepts a request
    without one but never shows the PIN, and pyatv 0.18 doesn't send it (postlund/pyatv#2894)."""

    def __init__(self, http) -> None:
        self._http = http

    def __getattr__(self, name):
        return getattr(self._http, name)

    async def post(self, path, headers=None, **kwargs):
        return await self._http.post(path, headers={"X-Apple-Client-Name": "Marquee", **(headers or {})}, **kwargs)


def _name_airplay_pairing() -> None:
    """Make pyatv's AirPlay pairing use _NamedHttp (once; does nothing if pyatv's internals moved)."""
    try:
        from pyatv.protocols.airplay import pairing
        original = pairing.pair_setup
    except (ImportError, AttributeError):
        return
    if getattr(original, "named", False):
        return

    def pair_setup(auth_type, connection):
        return original(auth_type, _NamedHttp(connection))

    pair_setup.named = True
    pairing.pair_setup = pair_setup


async def _close_quietly(handler) -> None:
    try:
        await handler.close()
    except Exception:
        pass


class AppleTVDriver(Driver):
    type_name = "appletv"
    description = "Apple TV (pyatv): touchpad, keyboard, now playing, apps"
    capabilities = frozenset({"power", "transport", "navigation", "apps", "touchpad", "keyboard", "now_playing"})
    supports_pairing = True
    options_schema = [
        {"key": "host", "label": "Host / IP", "type": "host", "required": True},
        {"key": "apps", "label": "App shortcuts", "type": "map",
         "help": "name -> bundle id (com.netflix.Netflix). The Remote screen also lists installed apps."},
        {"key": "companion_credentials", "label": "Companion credentials", "type": "secret",
         "help": "Optional: normally filled in by Pair"},
        {"key": "airplay_credentials", "label": "AirPlay credentials", "type": "secret",
         "help": "Optional: normally filled in by Pair"},
    ]
    setup_help = "Save the device, then press Pair and enter the PINs the Apple TV shows."

    def __init__(self, config) -> None:
        super().__init__(config)
        self.host = self.opt("host")
        self.apps_map: dict[str, str] = dict(self.opt("apps", {}) or {})
        self._atv = None
        self._lock = asyncio.Lock()
        self._pairing: dict[str, Any] | None = None
        self._artwork_cache: tuple[str, bytes, str] | None = None

    # -- connection ---------------------------------------------------------------

    def _creds(self, proto: str) -> str | None:
        return self.opt(f"{proto.lower()}_credentials", None) or self.load_credential(proto.lower())

    async def _scan(self):
        try:
            import pyatv
        except ImportError as e:
            raise DriverError("Apple TV support needs pyatv: pip install 'marquee[appletv]'") from e
        found = await pyatv.scan(asyncio.get_running_loop(), hosts=[self.host], timeout=5)
        if not found:
            self.update(online=False, power="off")
            raise DriverError(f"Apple TV not found at {self.host}")
        return found[0]

    async def _connect(self):
        if self._atv is not None:
            return self._atv
        async with self._lock:
            if self._atv is not None:
                return self._atv
            import pyatv
            from pyatv.const import Protocol

            async def connect(protocols):
                conf = await self._scan()
                for proto in protocols:
                    if creds := self._creds(proto):
                        conf.set_credentials(getattr(Protocol, proto), creds)
                return await pyatv.connect(conf, asyncio.get_running_loop())

            # What's playing travels over AirPlay, and only with a pairing.
            note = None if self._creds("AirPlay") else _NOTE_UNPAIRED
            try:
                atv = await connect(_PAIR_PROTOCOLS)
            except Exception as e:
                if note or isinstance(e, DriverError):
                    raise
                # A refused AirPlay pairing fails the whole connection. The remote control half
                # doesn't need it, so keep that working.
                self.log.warning("Apple TV: connecting without AirPlay (no Now Playing): %s", e)
                try:
                    atv = await connect(("Companion",))
                except Exception:
                    raise e from None
                note = _NOTE_REFUSED
            self._atv = atv
            self.update(media_note=note)
            self._wire(atv)
            self.update(online=True)
            self._read_power(atv)
            return atv

    def _wire(self, atv) -> None:
        """Subscribe to pushed updates (power, playback, keyboard, disconnects)."""
        drv = self

        class L:  # one listener object implementing every pyatv listener interface
            def playstatus_update(self, _u, playing):
                drv._on_playing(playing)

            def playstatus_error(self, _u, exc):
                drv.log.debug("push error: %s", exc)

            def powerstate_update(self, _old, new):
                drv.update(power="on" if new.name == "On" else "off")

            def focusstate_update(self, _old, new):
                drv.update(keyboard_focused=new.name == "Focused")

            # Only the current connection counts: a late goodbye from one we already replaced
            # must not throw away the new one.
            def connection_lost(self, exc):
                if drv._atv is atv:
                    drv.log.info("Apple TV connection lost: %s", exc)
                    drv._atv = None
                    drv.update(online=False)

            def connection_closed(self):
                if drv._atv is atv:
                    drv._atv = None

        self._listener = L()
        for attr in ("push_updater", "power", "keyboard"):
            try:
                getattr(atv, attr).listener = self._listener
            except Exception:
                pass
        try:
            atv.listener = self._listener
        except Exception:
            pass
        try:
            atv.push_updater.start()
        except Exception as e:
            self.log.debug("push updates unavailable: %s", e)

    def _read_power(self, atv) -> None:
        try:
            self.update(power={"On": "on", "Off": "off"}.get(atv.power.power_state.name, "unknown"))
        except Exception:
            pass

    def _on_playing(self, p) -> None:
        state = getattr(p.device_state, "name", "Idle").lower()
        app = None
        try:
            a = self._atv.metadata.app if self._atv else None
            app = a.name if a else None
        except Exception:
            pass
        subtitle = " · ".join(x for x in (p.series_name, p.artist, p.album) if x)
        if p.season_number and p.episode_number:
            subtitle = (subtitle + " · " if subtitle else "") + f"S{p.season_number} E{p.episode_number}"
        media_state = {"playing": "playing", "paused": "paused", "loading": "playing", "seeking": "playing"}.get(state, "idle")
        # Some apps say they're playing but not what: show the app rather than nothing.
        title = p.title or (app if media_state != "idle" else None)
        self.update(
            media_state=media_state,
            media_title=title,
            media_subtitle=subtitle or None,
            media_app=app if app != title else None,
            media_position=p.position,
            media_duration=p.total_time,
            media_updated_at=time.time(),
            artwork_id=p.hash if title else None,
            app=app,
        )

    def _drop(self) -> None:
        if self._atv is not None:
            try:
                self._atv.close()
            except Exception:
                pass
        self._atv = None

    async def stop(self) -> None:
        self._drop()

    async def _call(self, fn):
        try:
            atv = await self._connect()
            return await fn(atv)
        except DriverError:
            raise
        except Exception as e:  # pyatv raises many types; reconnect next time
            self._drop()
            self.update(online=False)
            raise DriverError(f"Apple TV: {e}") from e

    async def refresh(self) -> None:
        if self._pairing:  # leave the Apple TV alone while it shows a PIN
            if time.monotonic() - self._pairing["since"] < _PAIR_TIMEOUT:
                return
            await self._cancel_pairing()  # the prompt was closed without a PIN

        async def q(atv):
            self._read_power(atv)
            try:
                self._on_playing(await atv.metadata.playing())
            except Exception:
                pass
            try:
                self.update(keyboard_focused=atv.keyboard.text_focus_state.name == "Focused")
            except Exception:
                pass

        await self._call(q)

    # -- pairing -------------------------------------------------------------------

    async def pair_start(self) -> dict[str, Any]:
        import pyatv
        from pyatv.const import Protocol

        await self._cancel_pairing()
        self._drop()  # a live session can make the Apple TV refuse pair-setup
        conf = await self._scan()
        todo, disabled, notes = [], [], []
        for p in _PAIR_PROTOCOLS:
            svc = conf.get_service(getattr(Protocol, p))
            if svc is None:
                continue
            req = getattr(getattr(svc, "pairing", None), "name", None)  # pyatv PairingRequirement
            # An Apple TV open to everyone says AirPlay needs no pairing. That's true for sending
            # it video, but it only tells paired devices what's playing.
            is_tv = str((getattr(svc, "properties", None) or {}).get("model", "")).startswith("AppleTV")
            if req == "Unsupported" and p == "AirPlay":
                notes.append("Now Playing isn't available, because the Apple TV only lets its own user connect over "
                             "AirPlay. " + _PAIR_HINT["AirPlay"] + ".")
            if req == "Unsupported" or (req == "NotNeeded" and not (p == "AirPlay" and is_tv)):
                continue
            if req == "Disabled":
                disabled.append(p)
                continue
            todo.append(p)
        if not todo:
            if disabled:
                raise DriverError(f"the Apple TV has pairing turned off for {' and '.join(disabled)}. "
                                  + _PAIR_HINT["AirPlay"])  # both follow the Allow Access setting
            return {"done": True, "message": " ".join(
                ["This Apple TV doesn't ask for pairing, so there's no PIN to enter.", *notes])}
        if disabled:
            notes.append(f"The Apple TV has {' and '.join(disabled)} pairing turned off. " + _PAIR_HINT["AirPlay"] + ".")
        self._pairing = {"conf": conf, "todo": todo, "total": len(todo), "handler": None, "notes": notes,
                         "since": time.monotonic()}
        return await self._pair_next(pyatv, Protocol)

    async def _pair_next(self, pyatv, Protocol) -> dict[str, Any]:
        st = self._pairing
        proto = st["todo"][0]
        handler = None
        st["since"] = time.monotonic()
        if proto == "AirPlay":
            _name_airplay_pairing()
        try:
            handler = await pyatv.pair(st["conf"], getattr(Protocol, proto), asyncio.get_running_loop(), name="Marquee")
            await asyncio.wait_for(handler.begin(), 20)
        except Exception as e:
            if handler is not None:
                await _close_quietly(handler)
            self._pairing = None
            raise self._pair_error(proto, e, "start") from e
        st["handler"] = handler
        step = st["total"] - len(st["todo"]) + 1
        return {"needs_code": True, "step": proto,
                "message": f"Enter the 4-digit PIN shown on the Apple TV ({proto}, step {step} of {st['total']})."
                           + (" This is a new PIN, for showing what's playing." if proto == "AirPlay" and step > 1 else "")}

    async def pair_finish(self, code: str | None = None) -> dict[str, Any]:
        import pyatv
        from pyatv.const import Protocol

        st = self._pairing
        if not st or not st.get("handler"):
            raise DriverError("start pairing first")
        pin = str(code or "").strip()
        if not re.fullmatch(r"\d{4}", pin):
            raise DriverError("enter the 4-digit PIN shown on the Apple TV")
        handler, proto = st["handler"], st["todo"][0]
        try:
            handler.pin(pin)
            await asyncio.wait_for(handler.finish(), 20)
            if not handler.has_paired:
                raise DriverError("wrong PIN")
            self.save_credential(proto.lower(), handler.service.credentials)
        except Exception as e:
            self._pairing = None  # the Apple TV drops its PIN after a failed attempt
            err = e if isinstance(e, DriverError) else self._pair_error(proto, e, "finish")
            raise DriverError(f"{str(err).rstrip('.')}. Tap Pair to start again") from e
        finally:
            await _close_quietly(handler)
            st["handler"] = None
        st["todo"].pop(0)
        if st["todo"]:
            return await self._pair_next(pyatv, Protocol)
        self._pairing = None
        self._drop()  # reconnect with the new credentials
        return {"done": True, "message": " ".join(["Apple TV paired.", *st["notes"]])}

    def _pair_error(self, proto: str, e: BaseException, stage: str) -> DriverError:
        """Turn whatever pyatv raised into a message the person can act on (traceback goes to the log)."""
        self.log.warning("Apple TV %s pairing failed at %s", proto, stage, exc_info=e)
        detail = (str(e).strip() or type(e).__name__).rstrip(".")
        if m := re.search(r"BackOff=(\d+)", detail):
            secs = int(m.group(1))
            return DriverError(f"the Apple TV is holding off pairing for {secs} seconds after earlier attempts. "
                               f"Wait about {max(30, secs * 2)} seconds without trying, then tap Pair once; every "
                               "attempt during the wait makes it longer. If the wait keeps growing, restart the "
                               "Apple TV (Settings > System > Restart) and pair once")
        if isinstance(e, (asyncio.TimeoutError, TimeoutError)):
            return DriverError(f"{proto} pairing timed out. Wake the Apple TV (press a button on its remote) and try again")
        if isinstance(e, OSError) or type(e).__name__ == "ConnectionFailedError":  # pyatv wraps OSError
            return DriverError(f"couldn't connect to the Apple TV for {proto} pairing ({detail}). "
                               "Check that it's awake and on the same network as Marquee")
        if stage == "finish" and any(w in detail.lower() for w in ("auth", "pin", "verif", "proof", "0x02")):
            return DriverError(f"{proto} pairing failed: the PIN was wrong or expired")
        return DriverError(f"{proto} pairing failed: {detail}. " + _PAIR_HINT.get(proto, _PAIR_HINT["any"]))

    async def _cancel_pairing(self) -> None:
        if self._pairing and self._pairing.get("handler"):
            try:
                await self._pairing["handler"].close()
            except Exception:
                pass
        self._pairing = None

    # -- media extras --------------------------------------------------------------------

    async def apps(self) -> list[dict[str, str]]:
        try:
            lst = await self._call(lambda atv: atv.apps.app_list())
        except DriverError:
            lst = []
        out = [{"id": a.identifier, "name": a.name} for a in lst or []]
        if not out:
            out = [{"id": v, "name": k} for k, v in self.apps_map.items()]
        return sorted(out, key=lambda a: a["name"].lower())

    async def artwork(self) -> tuple[bytes, str] | None:
        key = self.state.get("artwork_id")
        if not key:
            return None
        if self._artwork_cache and self._artwork_cache[0] == key:
            return self._artwork_cache[1], self._artwork_cache[2]
        art = await self._call(lambda atv: atv.metadata.artwork(width=600))
        if not art:
            return None
        self._artwork_cache = (key, art.bytes, art.mimetype)
        return art.bytes, art.mimetype

    # -- commands --------------------------------------------------------------------

    async def cmd_power_on(self) -> None:
        await self._call(lambda atv: atv.power.turn_on())
        self.update(power="on")

    async def cmd_power_off(self) -> None:
        await self._call(lambda atv: atv.power.turn_off())
        self.update(power="off")

    async def cmd_launch_app(self, app: str) -> None:
        bundle = self.apps_map.get(app, app)
        await self._call(lambda atv: atv.apps.launch_app(bundle))

    def arg_choices(self, command: str, arg: str) -> list[str] | None:
        if command == "swipe" and arg == "direction":
            return list(_SWIPES)
        return super().arg_choices(command, arg)

    async def cmd_swipe(self, direction: str, distance: float = 1.0) -> None:
        """Touchpad swipe like the Remote app (distance 0.2-2.0 scales the gesture)."""
        if direction not in _SWIPES:
            raise DriverError("direction must be up, down, left or right")
        x1, y1, x2, y2 = _SWIPES[direction]
        f = max(0.2, min(2.0, float(distance)))
        cx, cy = 500, 500
        x1, y1 = int(cx + (x1 - cx) * f), int(cy + (y1 - cy) * f)
        x2, y2 = int(cx + (x2 - cx) * f), int(cy + (y2 - cy) * f)
        try:
            await self._call(lambda atv: atv.touch.swipe(x1, y1, x2, y2, int(150 + 100 * f)))
        except DriverError:
            # Older tvOS / no touch support: fall back to arrow keys.
            await self._call(lambda atv: getattr(atv.remote_control, direction)())

    async def cmd_text_set(self, text: str) -> None:
        await self._call(lambda atv: atv.keyboard.text_set(str(text)))

    async def cmd_text_append(self, text: str) -> None:
        await self._call(lambda atv: atv.keyboard.text_append(str(text)))

    async def cmd_text_clear(self) -> None:
        await self._call(lambda atv: atv.keyboard.text_clear())

    async def cmd_select_hold(self) -> None:
        """Press and hold select (context menus)."""
        from pyatv.const import InputAction

        await self._call(lambda atv: atv.remote_control.select(InputAction.Hold))

    async def cmd_set_position(self, position: float) -> None:
        await self._call(lambda atv: atv.remote_control.set_position(int(position)))
        self.update(media_position=int(position), media_updated_at=time.time())

    async def cmd_skip_forward(self, seconds: float = 10) -> None:
        await self._call(lambda atv: atv.remote_control.skip_forward(float(seconds)))

    async def cmd_skip_backward(self, seconds: float = 10) -> None:
        await self._call(lambda atv: atv.remote_control.skip_backward(float(seconds)))

    async def cmd_rewind(self) -> None:
        await self.cmd_skip_backward(10)

    async def cmd_fast_forward(self) -> None:
        await self.cmd_skip_forward(10)

    async def run_custom(self, command: str, **args):
        if command in _REMOTE:
            name = _REMOTE[command]
            return await self._call(lambda atv: getattr(atv.remote_control, name)())
        return await super().run_custom(command, **args)

    def extra_commands(self) -> list[str]:
        return list(_REMOTE)
