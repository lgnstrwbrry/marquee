"""HTTP + WebSocket API and static web app."""

from __future__ import annotations

import asyncio
import re
import logging
import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Body, Depends, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import __version__
from .activities import ActivityEngine, ActivityError

from .config import STYLES, THEMES, AppConfig, ConfigError, load_yaml, substitute_env
from .config_store import ConfigStore, VersionConflict
from .controls import effective_controls
from .icons import DEFAULT_DEVICE_ICONS, ICON_SET, IconError, IconStore
from .devices import DeviceManager
from .config import DeviceConfig
from .drivers import DriverError, UnsupportedCommand, available, get_driver_class, load_plugins
from .drivers.base import STANDARD_COMMANDS
from .events import EventBus

log = logging.getLogger(__name__)
WEB_DIR = Path(__file__).parent / "web"

VOLUME_ACTIONS = {"volume_up", "volume_down", "set_volume", "mute", "mute_toggle"}
NAV_ACTIONS = {"up", "down", "left", "right", "select", "back", "home", "menu", "info"}
TRANSPORT_ACTIONS = {"play", "pause", "play_pause", "stop", "rewind", "fast_forward", "next", "previous"}


def _sd_notify(message: str) -> None:
    """Minimal sd_notify (no dependency): tells systemd we're ready / still alive."""
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return
    import socket

    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.connect(addr)
            s.sendall(message.encode())
    except OSError:
        pass


async def _systemd_watchdog() -> None:
    """READY=1 once started, then WATCHDOG=1 pings from the event loop: if the loop
    hangs, the pings stop and systemd restarts the service."""
    _sd_notify("READY=1")
    usec = int(os.environ.get("WATCHDOG_USEC", "0") or 0)
    if not usec:
        return
    while True:
        await asyncio.sleep(usec / 2_000_000)
        _sd_notify("WATCHDOG=1")


class Controller:
    """Owns config, devices and the activity engine; supports hot reload and editing."""

    def __init__(self, config_path: str | Path | None = None, config: AppConfig | None = None) -> None:
        self.config_path = Path(config_path) if config_path else None
        self.store: ConfigStore | None = None
        if config is None:
            if self.config_path is None or not self.config_path.exists():
                raise ConfigError(f"config file not found: {self.config_path}")
            raw = load_yaml(self.config_path.read_text(encoding="utf-8")) or {}
            data_dir = os.environ.get("MARQUEE_DATA_DIR") or (raw.get("server") or {}).get("data_dir") or "data"
            self.store = ConfigStore(self.config_path, data_dir)
            config = self.store.load()
        self.config: AppConfig = config
        self.bus = EventBus()
        self.devices: DeviceManager | None = None
        self.engine: ActivityEngine | None = None
        self._reload_lock = asyncio.Lock()

    @property
    def data_dir(self) -> Path:
        return Path(os.environ.get("MARQUEE_DATA_DIR", self.config.server.data_dir))

    @property
    def editable(self) -> bool:
        return self.store is not None and self.config.server.config_editing

    async def start(self) -> None:
        load_plugins(os.environ.get("MARQUEE_PLUGIN_DIR", self.data_dir / "plugins"))
        self.devices = DeviceManager(self.config, self.bus, self.data_dir)
        await self.devices.start()
        self.engine = ActivityEngine(self.config, self.devices, self.bus, self.data_dir)
        self.engine.load_state()
        self.bus.log(f"Marquee {__version__} started: {len(self.devices.drivers)} devices, "
                     f"{len(self.config.activities)} activities")

    async def stop(self) -> None:
        if self.engine:
            await self.engine.cancel()
        if self.devices:
            await self.devices.stop()

    async def reload(self) -> None:
        if not self.store:
            raise ConfigError("no config file to reload")
        async with self._reload_lock:
            new = self.store.load()  # validate before tearing anything down
            running = list(self.engine.running().values()) if self.engine else []
            await self.stop()
            self.config = new
            await self.start()
            if self.engine:
                self.engine.restore(running)      # each lands in its (possibly changed) room
            self.bus.publish("reload")

    def activities(self) -> list[dict[str, Any]]:
        return [
            {
                "id": a.id, "name": a.name, "icon": a.icon, "description": a.description,
                "room": self.config.activity_room(a), "room_set": a.room or None,
                "devices": a.devices(),
                "controls": effective_controls(a, self.devices.drivers if self.devices else {}).model_dump(),
                "controls_set": a.controls.model_dump(exclude_none=True),
                "buttons": [b.model_dump() for b in a.buttons],
            }
            for a in self.config.activities
        ]

    def status(self) -> dict[str, Any]:
        assert self.engine and self.devices
        return {
            "title": self.config.server.title,
            "version": __version__,
            "rooms": self.config.room_names(),
            "room_icons": self.config.room_icons(),
            "theme": self.config.server.theme,
            "style": self.config.server.style,
            "activity": self.engine.snapshot(),
            "activities": self.activities(),
            "devices": self.devices.snapshot(),
        }


def create_app(config_path: str | Path | None = None, config: AppConfig | None = None) -> FastAPI:
    ctl = Controller(config_path, config)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await ctl.start()
        watchdog = asyncio.create_task(_systemd_watchdog())
        try:
            yield
        finally:
            watchdog.cancel()
            await ctl.stop()

    app = FastAPI(title="Marquee", version=__version__, lifespan=lifespan)
    app.state.controller = ctl

    # -- auth ------------------------------------------------------------------

    def token_ok(supplied: str | None) -> bool:
        expected = ctl.config.server.api_token
        if not expected:
            return True
        return bool(supplied) and secrets.compare_digest(supplied, expected)

    async def require_auth(request: Request) -> None:
        header = request.headers.get("authorization", "")
        supplied = header[7:] if header.lower().startswith("bearer ") else None
        if not token_ok(supplied):
            raise HTTPException(status_code=401, detail="invalid or missing API token")

    auth = [Depends(require_auth)]

    # -- errors ----------------------------------------------------------------

    @app.exception_handler(UnsupportedCommand)
    async def _unsupported(_: Request, e: UnsupportedCommand):
        return JSONResponse({"detail": str(e)}, status_code=400)

    @app.exception_handler(DriverError)
    async def _driver(_: Request, e: DriverError):
        return JSONResponse({"detail": str(e)}, status_code=502)

    @app.exception_handler(ActivityError)
    async def _activity(_: Request, e: ActivityError):
        return JSONResponse({"detail": str(e)}, status_code=404 if "unknown" in str(e) else 409)

    @app.exception_handler(VersionConflict)
    async def _conflict(_: Request, e: VersionConflict):
        return JSONResponse({"detail": str(e)}, status_code=409)

    @app.exception_handler(ConfigError)
    async def _config(_: Request, e: ConfigError):
        return JSONResponse({"detail": str(e)}, status_code=422)

    @app.exception_handler(Exception)
    async def _unexpected(request: Request, e: Exception):
        # Say what went wrong instead of a bare "Internal Server Error"; the traceback is logged.
        log.error("unhandled error on %s %s", request.method, request.url.path, exc_info=e)
        detail = f"{type(e).__name__}: {e}".strip().rstrip(":")
        return JSONResponse({"detail": "Unexpected error: " + detail[:300]}, status_code=500)

    async def maybe_wait(task: asyncio.Task | None, wait: bool, room: str | None = None) -> dict[str, Any]:
        if wait and task is not None:
            await task
        return ctl.engine.snapshot(room)  # type: ignore[union-attr]

    # -- open endpoints ----------------------------------------------------------

    @app.get("/api/health")
    async def health():
        return {"ok": True, "version": __version__}

    @app.get("/api/info")
    async def info():
        return {"title": ctl.config.server.title, "version": __version__,
                "auth_required": bool(ctl.config.server.api_token), "drivers": available(),
                "config_editing": ctl.editable}

    # -- status / activities -------------------------------------------------

    @app.get("/api/status", dependencies=auth)
    async def status():
        return ctl.status()

    @app.get("/api/activities", dependencies=auth)
    async def activities():
        return ctl.activities()

    @app.post("/api/activities/{activity_id}/start", dependencies=auth)
    async def start_activity(activity_id: str, wait: bool = Query(False)):
        task = await ctl.engine.start(activity_id)  # type: ignore[union-attr]
        return await maybe_wait(task, wait, ctl.engine.last_room)  # type: ignore[union-attr]

    @app.get("/api/activities/{activity_id}/fix", dependencies=auth)
    async def fix_plan(activity_id: str):
        """What Fix would resend, per device."""
        return ctl.engine.fix_plan(activity_id)  # type: ignore[union-attr]

    @app.post("/api/activities/{activity_id}/fix", dependencies=auth)
    async def fix_activity(activity_id: str, body: dict[str, Any] | None = Body(default=None),
                           wait: bool = Query(False)):
        """Send the start commands again (one device, or all), ignoring "already on"."""
        task = await ctl.engine.fix(activity_id, (body or {}).get("device"))  # type: ignore[union-attr]
        return await maybe_wait(task, wait, ctl.engine.last_room)  # type: ignore[union-attr]

    # ``room`` scopes stop / cancel / all-off / the remote to one room. Without it they act on
    # every room (stop, cancel, all-off) or the room that changed last (remote), as before rooms.

    @app.get("/api/activity", dependencies=auth)
    async def activity_status(room: str | None = Query(None)):
        return ctl.engine.snapshot(room)  # type: ignore[union-attr]

    @app.post("/api/activity/stop", dependencies=auth)
    async def stop_activity(wait: bool = Query(False), room: str | None = Query(None)):
        return await maybe_wait(await ctl.engine.stop(room), wait, room)  # type: ignore[union-attr]

    @app.post("/api/activity/cancel", dependencies=auth)
    async def cancel_activity(room: str | None = Query(None)):
        await ctl.engine.cancel(room)  # type: ignore[union-attr]
        return ctl.engine.snapshot(room)  # type: ignore[union-attr]

    @app.post("/api/all-off", dependencies=auth)
    async def all_off(wait: bool = Query(False), room: str | None = Query(None)):
        task = await ctl.engine.all_off(room)  # type: ignore[union-attr]
        return await maybe_wait(task, wait, ctl.engine.last_room)  # type: ignore[union-attr]

    # -- devices -------------------------------------------------------------

    @app.get("/api/devices", dependencies=auth)
    async def devices():
        return ctl.devices.snapshot()  # type: ignore[union-attr]

    @app.get("/api/devices/{device_id}", dependencies=auth)
    async def device(device_id: str):
        return ctl.devices.get(device_id).describe()  # type: ignore[union-attr]

    @app.post("/api/devices/{device_id}/refresh", dependencies=auth)
    async def refresh(device_id: str):
        return await ctl.devices.refresh(device_id)  # type: ignore[union-attr]

    @app.post("/api/devices/{device_id}/commands/{command}", dependencies=auth)
    async def command(device_id: str, command: str, args: dict[str, Any] | None = Body(default=None)):
        return await ctl.devices.execute(device_id, command, args or {}, interactive=True)  # type: ignore[union-attr]

    @app.post("/api/devices/{device_id}/pair/start", dependencies=auth)
    async def pair_start(device_id: str):
        return await ctl.devices.get(device_id).pair_start()  # type: ignore[union-attr]

    @app.post("/api/devices/{device_id}/pair/finish", dependencies=auth)
    async def pair_finish(device_id: str, body: dict[str, Any] | None = Body(default=None)):
        return await ctl.devices.get(device_id).pair_finish((body or {}).get("code"))  # type: ignore[union-attr]

    @app.post("/api/devices/{device_id}/learn", dependencies=auth)
    async def learn(device_id: str, body: dict[str, Any] | None = Body(default=None)):
        code = await ctl.devices.get(device_id).learn_code(float((body or {}).get("timeout", 20)))  # type: ignore[union-attr]
        return {"code": code}

    @app.get("/api/devices/{device_id}/inputs", dependencies=auth)
    async def device_inputs(device_id: str):
        """Inputs for pickers: your names, what the device reports (when it's on), the standard list."""
        return await ctl.devices.get(device_id).input_choices()  # type: ignore[union-attr]

    @app.get("/api/devices/{device_id}/apps", dependencies=auth)
    async def device_apps(device_id: str):
        return await ctl.devices.get(device_id).apps()  # type: ignore[union-attr]

    @app.get("/api/devices/{device_id}/artwork", dependencies=auth)
    async def device_artwork(device_id: str):
        art = await ctl.devices.get(device_id).artwork()  # type: ignore[union-attr]
        if not art:
            raise HTTPException(404, "no artwork")
        return Response(content=art[0], media_type=art[1] or "image/jpeg", headers={"Cache-Control": "no-store"})

    # -- remote: routes buttons to the current activity's devices -------------

    @app.post("/api/remote/{action}", dependencies=auth)
    async def remote(action: str, args: dict[str, Any] | None = Body(default=None),
                     room: str | None = Query(None)):
        engine = ctl.engine
        eng = engine.room(engine.last_room if room is None else room)  # type: ignore[union-attr]
        act = eng._activity_or_none(eng.current)
        if act is None:
            raise HTTPException(409, "no activity is running" + (f" in {room}" if room else ""))
        c = effective_controls(act, ctl.devices.drivers)  # type: ignore[union-attr]
        if action in VOLUME_ACTIONS:
            target = c.volume
        elif action in NAV_ACTIONS:
            target = c.navigation or c.transport
        elif action in TRANSPORT_ACTIONS:
            target = c.transport or c.navigation
        else:
            raise HTTPException(400, f"unknown remote action '{action}'")
        if not target:
            raise HTTPException(409, f"activity '{act.id}' has no device for '{action}'")
        return await ctl.devices.execute(target, action, args or {}, interactive=True)  # type: ignore[union-attr]

    # -- admin ----------------------------------------------------------------

    @app.post("/api/config/reload", dependencies=auth)
    async def reload():
        await ctl.reload()
        return {"ok": True, "devices": len(ctl.config.devices), "activities": len(ctl.config.activities)}

    # -- configuration editing ------------------------------------------------------

    def store() -> ConfigStore:
        if not ctl.editable:
            raise HTTPException(403, "config editing is disabled (server.config_editing) or no config file")
        return ctl.store  # type: ignore[return-value]

    def secret_keys_for(dev_type: str) -> set[str]:
        try:
            cls = get_driver_class(dev_type)
        except DriverError:
            return set()
        return {f["key"] for f in cls.options_schema if f.get("type") == "secret"}

    async def applied(version: str) -> dict[str, Any]:
        await ctl.reload()
        return {"ok": True, "version": version}

    @app.get("/api/config", dependencies=auth)
    async def get_config():
        snap = store().snapshot()
        snap["auth_enabled"] = bool(ctl.config.server.api_token)
        return snap

    @app.get("/api/config/schema", dependencies=auth)
    async def config_schema():
        drivers = {}
        for t in available():
            try:
                drivers[t] = get_driver_class(t).schema()
            except Exception as e:  # optional dependency missing etc.
                drivers[t] = {"type": t, "description": f"unavailable: {e}", "options": [], "capabilities": []}
        return {
            "drivers": drivers,
            "icons": ICON_SET,
            "default_device_icons": DEFAULT_DEVICE_ICONS,
            "standard_commands": list(STANDARD_COMMANDS),
        }

    @app.post("/api/config/devices", dependencies=auth)
    async def create_device(body: dict[str, Any] = Body(...)):
        dev = body.get("device") or {}
        v = store().upsert_device(dev, None, body.get("version"), secret_keys_for(str(dev.get("type", ""))))
        return await applied(v)

    @app.put("/api/config/devices/{device_id}", dependencies=auth)
    async def update_device(device_id: str, body: dict[str, Any] = Body(...)):
        dev = body.get("device") or {}
        v = store().upsert_device(dev, device_id, body.get("version"), secret_keys_for(str(dev.get("type", ""))))
        return await applied(v)

    @app.delete("/api/config/devices/{device_id}", dependencies=auth)
    async def delete_device(device_id: str, version: str | None = Query(None)):
        return await applied(store().delete_device(device_id, version))

    @app.post("/api/config/activities", dependencies=auth)
    async def create_activity(body: dict[str, Any] = Body(...)):
        return await applied(store().upsert_activity(body.get("activity") or {}, None, body.get("version")))

    @app.put("/api/config/activities/{activity_id}", dependencies=auth)
    async def update_activity(activity_id: str, body: dict[str, Any] = Body(...)):
        return await applied(store().upsert_activity(body.get("activity") or {}, activity_id, body.get("version")))

    @app.delete("/api/config/activities/{activity_id}", dependencies=auth)
    async def delete_activity(activity_id: str, version: str | None = Query(None)):
        if ctl.engine and activity_id in ctl.engine.running().values():
            raise HTTPException(409, "stop this activity before deleting it")
        return await applied(store().delete_activity(activity_id, version))

    @app.put("/api/config/rooms/{name}", dependencies=auth)
    async def set_room(name: str, body: dict[str, Any] = Body(...)):
        """Room settings (just the icon for now); {"icon": null} goes back to the default."""
        return await applied(store().set_room_icon(name, body.get("icon"), body.get("version")))

    @app.put("/api/config/theme", dependencies=auth)
    async def set_theme(body: dict[str, Any] = Body(...)):
        """Default colour theme for every phone that hasn't picked its own."""
        theme = str(body.get("theme", ""))
        if theme not in THEMES:
            raise HTTPException(400, f"theme must be one of {THEMES}")
        return await applied(store().set_theme(theme, body.get("version")))

    @app.put("/api/config/style", dependencies=auth)
    async def set_style(body: dict[str, Any] = Body(...)):
        """Default style for every phone that hasn't picked its own."""
        style = str(body.get("style", ""))
        if style not in STYLES:
            raise HTTPException(400, f"style must be one of {STYLES}")
        return await applied(store().set_style(style, body.get("version")))

    @app.post("/api/config/reorder", dependencies=auth)
    async def reorder(body: dict[str, Any] = Body(...)):
        return await applied(store().reorder(body.get("section", ""), list(body.get("ids") or []), body.get("version")))

    scan_lock = asyncio.Lock()

    @app.post("/api/discovery/scan", dependencies=auth)
    async def discovery_scan():
        """Find devices on the local network (only when asked). Marks the ones already set up."""
        from . import discovery
        if scan_lock.locked():
            raise HTTPException(409, "A scan is already running")
        async with scan_lock:
            result = await discovery.scan()
        cfg = ctl.config
        by_ip: dict[str, Any] = {}
        by_mac: dict[str, Any] = {}
        for dev in (cfg.devices if cfg else []):
            host = str(getattr(dev, "host", None) or (dev.options or {}).get("host") or "")
            base = str((dev.options or {}).get("base_url") or "")
            m = re.search(r"//([^/:]+)", base)
            for ip in filter(None, (host, m.group(1) if m else "")):
                by_ip[ip] = dev
            if dev.wake_on_lan:
                by_mac[dev.wake_on_lan.upper().replace("-", ":")] = dev
        for d in result["devices"]:
            dev = by_ip.get(d["ip"]) or (by_mac.get(d["mac"]) if d["mac"] else None)
            if dev is not None:
                d["configured"] = {"id": dev.id, "name": dev.name or dev.id, "type": dev.type,
                                   "wake_on_lan": dev.wake_on_lan, "same_ip": by_ip.get(d["ip"]) is dev}
        return result

    @app.post("/api/config/devices/test", dependencies=auth)
    async def test_device(body: dict[str, Any] = Body(...)):
        """Try a device's settings without saving: connect and read its state."""
        st = store()
        raw = dict(body.get("device") or {})
        live = ctl.devices.drivers.get(raw.get("id", "")) if ctl.devices else None
        resolved = {k: (substitute_env(v, st.env()) if isinstance(v, str) else v) for k, v in raw.items()}
        resolved.setdefault("id", "test")
        try:
            dc = DeviceConfig.model_validate(resolved)
        except Exception as e:
            raise HTTPException(422, f"invalid settings: {e}") from None
        # A device that is already running with the same settings is tested in
        # place (receivers often allow only one control connection).
        if live is not None and live.config.model_dump() == dc.model_dump():
            try:
                await ctl.devices.refresh(dc.id)  # type: ignore[union-attr]
                return {"ok": True, "state": dict(live.state)}
            except Exception as e:
                return {"ok": False, "error": str(e), "state": dict(live.state)}
        try:
            drv = get_driver_class(dc.type)(dc)
        except Exception as e:
            return {"ok": False, "error": str(e)}
        try:
            await drv.start()
            await asyncio.sleep(0.3)
            await asyncio.wait_for(drv.refresh(), 10)
            await asyncio.sleep(0.5)  # let push-style drivers (receivers) deliver replies
            ok = drv.state.get("online") is not False
            return {"ok": ok, "state": dict(drv.state), "error": None if ok else "device did not respond"}
        except asyncio.TimeoutError:
            return {"ok": False, "error": "timed out", "state": dict(drv.state)}
        except Exception as e:
            return {"ok": False, "error": str(e), "state": dict(drv.state)}
        finally:
            try:
                await drv.stop()
            except Exception:
                pass

    @app.get("/api/config/raw", dependencies=auth)
    async def get_raw():
        st = store()
        text = st.text()
        return {"text": text, "version": st.version_of(text)}

    @app.put("/api/config/raw", dependencies=auth)
    async def put_raw(body: dict[str, Any] = Body(...)):
        return await applied(store().put_raw(str(body.get("text", "")), body.get("version")))

    @app.get("/api/config/backups", dependencies=auth)
    async def backups():
        return store().backups()

    @app.post("/api/config/backups/{name}/restore", dependencies=auth)
    async def restore_backup(name: str, body: dict[str, Any] | None = Body(default=None)):
        return await applied(store().restore(name, (body or {}).get("version")))

    @app.put("/api/config/secrets/{name}", dependencies=auth)
    async def put_secret(name: str, body: dict[str, Any] = Body(...)):
        st = store()
        value = str(body.get("value", ""))
        if not value:
            raise HTTPException(422, "value is required")
        st.secrets.set(name, value)
        await ctl.reload()
        return {"ok": True}

    @app.delete("/api/config/secrets/{name}", dependencies=auth)
    async def delete_secret(name: str):
        st = store()
        st.secrets.delete(name)
        try:
            await ctl.reload()
        except ConfigError as e:  # still referenced and now missing
            return {"ok": True, "warning": str(e)}
        return {"ok": True}

    @app.get("/api/events/history", dependencies=auth)
    async def history():
        return list(ctl.bus.history)

    # -- system management (Pi image), backup/restore, access token -------------
    from .system import router as system_router

    app.include_router(system_router(ctl, auth))

    # -- websocket -------------------------------------------------------------

    @app.websocket("/ws")
    async def ws(websocket: WebSocket, token: str | None = Query(None)):
        if not token_ok(token):
            await websocket.close(code=4401)
            return
        await websocket.accept()
        q = ctl.bus.subscribe()
        try:
            await websocket.send_json({"type": "hello", **ctl.status()})
            while True:
                try:
                    event = await asyncio.wait_for(q.get(), 25)
                except asyncio.TimeoutError:
                    event = {"type": "ping"}
                if event.get("type") == "reload":
                    event = {"type": "hello", **ctl.status()}
                await websocket.send_json(event)
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            ctl.bus.unsubscribe(q)

    # -- custom icons ------------------------------------------------------------

    def icon_store() -> IconStore:
        return IconStore(ctl.data_dir)

    @app.get("/api/icons", dependencies=auth)
    async def list_icons():
        return [{"icon": f"custom:{n}", "url": f"/icons/{n}"} for n in icon_store().list()]

    @app.post("/api/icons", dependencies=auth)
    async def upload_icon(request: Request):
        if not ctl.config.server.config_editing:
            raise HTTPException(403, "config editing is disabled")
        body = await request.body()
        try:
            name = icon_store().save(body)
        except IconError as e:
            raise HTTPException(422, str(e)) from None
        return {"icon": f"custom:{name}", "url": f"/icons/{name}"}

    @app.delete("/api/icons/{name}", dependencies=auth)
    async def delete_icon(name: str):
        if not ctl.config.server.config_editing:
            raise HTTPException(403, "config editing is disabled")
        try:
            icon_store().delete(name)
        except (IconError, FileNotFoundError):
            raise HTTPException(404, "no such icon") from None
        return {"ok": True}

    @app.get("/icons/{name}", include_in_schema=False)
    async def serve_icon(name: str):
        # Public like the rest of the web app's static files (images, not data);
        # <img> tags can't send the API token.
        st = icon_store()
        try:
            path = st.path(name)
        except (IconError, FileNotFoundError):
            raise HTTPException(404, "no such icon") from None
        return FileResponse(path, media_type=st.media_type(name), headers={
            "Cache-Control": "public, max-age=31536000, immutable",  # name is a content hash
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'",
        })

    # -- static web app ------------------------------------------------------------

    @app.get("/", include_in_schema=False)
    async def index():
        # The version goes on the page (so an open app notices an update) and on its script and
        # style links (so a phone never mixes a new page with old scripts from its cache).
        html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
        html = html.replace("<html ", f'<html data-version="{__version__}" ', 1)
        html = re.sub(r'((?:src|href)="[\w-]+\.(?:js|css))"', rf'\1?v={__version__}"', html)
        return Response(html, media_type="text/html", headers={"Cache-Control": "no-cache"})

    class WebFiles(StaticFiles):
        """Always check for a newer copy; browsers otherwise guess how long to keep files."""

        def file_response(self, *args: Any, **kwargs: Any) -> Response:
            r = super().file_response(*args, **kwargs)
            r.headers["Cache-Control"] = "no-cache"
            return r

    app.mount("/", WebFiles(directory=WEB_DIR), name="web")
    return app
