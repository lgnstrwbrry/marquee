"""DeviceManager: owns driver instances, polling, per-device locking and Wake-on-LAN."""

from __future__ import annotations

import asyncio
import inspect
import logging
from pathlib import Path
from typing import Any

from .config import AppConfig
from .drivers import Driver, DriverError, UnsupportedCommand, get_driver_class
from .drivers.transports import wake_on_lan
from .events import EventBus

log = logging.getLogger(__name__)

ACTIVE_TRANSITIONS = ("warming", "cooling")


class DeviceManager:
    def __init__(self, config: AppConfig, bus: EventBus, data_dir: str | Path | None = None) -> None:
        self.config = config
        self.bus = bus
        self.data_dir = Path(data_dir or config.server.data_dir)
        self.drivers: dict[str, Driver] = {}
        self.init_errors: dict[str, str] = {}
        self._locks: dict[str, asyncio.Lock] = {}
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

    async def execute(self, device_id: str, command: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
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
        if command == "power_on" and dc.wake_on_lan:
            try:
                await wake_on_lan(dc.wake_on_lan, str(dc.options.get("wol_broadcast", "255.255.255.255")))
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

        async with self._locks[device_id]:
            result = await d.execute(command, **args)
        self.bus.publish("command", device=device_id, command=command, args=args)
        return {"device": device_id, "command": command, "skipped": False, "result": result}
