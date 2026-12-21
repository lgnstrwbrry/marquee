"""DeviceManager: owns driver instances, polling, per-device locking and Wake-on-LAN."""

from __future__ import annotations

import asyncio
import inspect
import logging
from pathlib import Path
from typing import Any

from .config import AppConfig
from .drivers import Driver, DriverError, UnsupportedCommand, get_driver_class
from .drivers.transports import wake_device
from .events import EventBus

log = logging.getLogger(__name__)

ACTIVE_TRANSITIONS = ("warming", "cooling")

# Key presses from the app that are better dropped than queued: a held volume button or a fast
# swipe can send them faster than an IR blaster can transmit, and a backlog keeps "pressing"
# after you let go (and fights the original remote). Activity steps are never dropped.
DROPPABLE = frozenset({"volume_up", "volume_down", "up", "down", "left", "right", "channel_up", "channel_down"})
MAX_WAITING = 1           # this many of the same press already waiting for the device: drop new ones
STALE_AFTER = 1.5         # s; a press that waited longer than this for its turn is dropped


class DeviceManager:
    def __init__(self, config: AppConfig, bus: EventBus, data_dir: str | Path | None = None) -> None:
        self.config = config
        self.bus = bus
        self.data_dir = Path(data_dir or config.server.data_dir)
        self.drivers: dict[str, Driver] = {}
        self.init_errors: dict[str, str] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._waiting: dict[tuple[str, str], int] = {}
        self._pollers: list[asyncio.Task] = []

    # -- lifecycle -----------------------------------------------------------

    async def start(self) -> None:
        for dc in self.config.devices:
            if not dc.enabled:
                continue
            try:
                driver = get_driver_class(dc.type)(dc)
            except Exception as e:  # bad options shouldn't take the whole controller down
                self.init_errors[dc.id] = str(e)
                self.bus.log(f"device '{dc.id}' failed to initialise: {e}", "error", device=dc.id)
                continue
            driver.storage = self.data_dir / "devices" / dc.id
            driver.on_change(self._changed)
            self.drivers[dc.id] = driver
            self._locks[dc.id] = asyncio.Lock()
            try:
                await driver.start()
            except Exception as e:
                self.bus.log(f"device '{dc.id}' start failed: {e}", "warning", device=dc.id)
            if driver.can_read_state and dc.poll_interval > 0:
                self._pollers.append(asyncio.create_task(self._poll(driver, dc.poll_interval), name=f"poll:{dc.id}"))

    async def stop(self) -> None:
        for t in self._pollers:
            t.cancel()
        await asyncio.gather(*self._pollers, return_exceptions=True)
        self._pollers.clear()
        for d in self.drivers.values():
            try:
                await d.stop()
            except Exception:
                log.exception("error stopping %s", d.id)

    # -- state ---------------------------------------------------------------

    def _changed(self, driver: Driver, changed: dict[str, Any]) -> None:
        self.bus.publish("device_state", device=driver.id, changed=changed, state=dict(driver.state))

    async def _poll(self, driver: Driver, interval: float) -> None:
        await asyncio.sleep(0.2)
        while True:
            try:
                async with self._locks[driver.id]:
                    await asyncio.wait_for(driver.refresh(), 15)
            except asyncio.CancelledError:
                raise
            except (DriverError, asyncio.TimeoutError) as e:
                log.debug("poll %s: %s", driver.id, e)
                if driver.state.get("online") is not False:
                    driver.update(online=False)
            except Exception:
                log.exception("poll %s crashed", driver.id)
            # Poll faster while a projector/AVR is warming or cooling.
            fast = driver.state.get("power") in ACTIVE_TRANSITIONS
            await asyncio.sleep(min(interval, 2.0) if fast else interval)

    async def _execute_droppable(self, d: Driver, command: str, args: dict[str, Any]) -> dict[str, Any]:
        key = (d.id, command)
        skipped = {"device": d.id, "command": command, "skipped": True}
        if self._waiting.get(key, 0) >= MAX_WAITING:
            log.debug("%s.%s dropped: one already waiting", d.id, command)
            return {**skipped, "reason": "device busy; press dropped"}
        loop = asyncio.get_running_loop()
        queued = loop.time()
        self._waiting[key] = self._waiting.get(key, 0) + 1
        waiting = True
        try:
            async with self._locks[d.id]:
                self._waiting[key] -= 1
                waiting = False
                if loop.time() - queued > STALE_AFTER:
                    log.debug("%s.%s dropped: waited %.1fs", d.id, command, loop.time() - queued)
                    return {**skipped, "reason": "waited too long; press dropped"}
                result = await d.execute(command, **args)
        finally:
            if waiting:
                self._waiting[key] -= 1
        self.bus.publish("command", device=d.id, command=command, args=args)
        return {"device": d.id, "command": command, "skipped": False, "result": result}

    def get(self, device_id: str) -> Driver:
        try:
            return self.drivers[device_id]
        except KeyError:
            if device_id in self.init_errors:
                raise DriverError(f"device '{device_id}' is unavailable: {self.init_errors[device_id]}") from None
            raise DriverError(f"unknown device '{device_id}'") from None

    def snapshot(self) -> list[dict[str, Any]]:
        out = []
        for dc in self.config.devices:
            if dc.id in self.drivers:
                out.append(self.drivers[dc.id].describe())
            elif dc.enabled:
                from .icons import default_icon

                out.append({"id": dc.id, "name": dc.display_name, "type": dc.type, "room": dc.room,
                            "icon": dc.icon or default_icon(dc.type),
                            "error": self.init_errors.get(dc.id), "capabilities": [], "commands": [],
                            "inputs": [], "state": {"online": False, "power": "unknown"}})
        return out

    async def refresh(self, device_id: str) -> dict[str, Any]:
        d = self.get(device_id)
        async with self._locks[device_id]:
            await asyncio.wait_for(d.refresh(), 15)
        return dict(d.state)

    # -- commands ------------------------------------------------------------

    async def execute(self, device_id: str, command: str, args: dict[str, Any] | None = None,
                      interactive: bool = False) -> dict[str, Any]:
        """Run a command. ``interactive`` (a press in the app) lets repeatable presses be dropped
        rather than queued when the device can't keep up; see DROPPABLE."""
        d = self.get(device_id)
        args = dict(args or {})
        force = bool(args.pop("force", False))
        if command not in d.commands():
            raise UnsupportedCommand(f"device '{device_id}' ({d.type_name}) has no command '{command}'")

        if command in ("power_on", "power_off") and not force and not d.idempotent_power:
            if d.can_read_state:
                try:
                    async with self._locks[device_id]:
                        await asyncio.wait_for(d.refresh(), 4)
                except Exception:
                    pass  # unknown: just send the command
            p = d.state.get("power")
            if (command == "power_on" and p in ("on", "warming")) or (command == "power_off" and p in ("off", "cooling")):
                return {"device": device_id, "command": command, "skipped": True, "reason": f"already {p}"}

        dc = d.config
        if command == "power_on" and (macs := d.wake_macs()):
            try:
                await wake_device(macs, dc.options.get("host"), dc.options.get("wol_broadcast"))
                await asyncio.sleep(float(dc.options.get("wol_delay", 2)))
            except DriverError as e:
                self.bus.log(f"{device_id}: Wake-on-LAN failed: {e}", "warning", device=device_id)

        method = getattr(d, f"cmd_{command}", None)
        if method is not None:
            params = inspect.signature(method).parameters
            if force and "force" in params:
                args["force"] = True
            try:
                inspect.signature(method).bind(**args)
            except TypeError as e:
                raise DriverError(f"{device_id}.{command}: bad arguments ({e})") from None

        if interactive and command in DROPPABLE:
            return await self._execute_droppable(d, command, args)
        async with self._locks[device_id]:
            try:
                result = await d.execute(command, **args)
            except ValueError as e:          # a value the driver can't use, e.g. a word for a volume
                log.debug("%s.%s failed", device_id, command, exc_info=e)
                raise DriverError(f"{d.name}: {command.replace('_', ' ')}: {e}") from e
        self.bus.publish("command", device=device_id, command=command, args=args)
        return {"device": device_id, "command": command, "skipped": False, "result": result}
