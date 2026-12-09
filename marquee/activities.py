"""Activity engine: runs start/stop sequences, handles switching and cancellation.

Every room runs its own activity, independently: starting a movie in the theater doesn't stop
the living room. ``RoomEngine`` runs one room; ``ActivityEngine`` holds one per room and keeps
a room from powering off a device that another room's running activity is using (a shared
receiver, say). Setups without rooms have a single house-wide room "" and behave as before.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Any

from .config import Activity, AppConfig, Step
from .devices import DeviceManager
from .drivers import DriverError
from .events import EventBus

log = logging.getLogger(__name__)


class ActivityError(Exception):
    pass


ALL = "*"   # pseudo-room for "turn the whole house off"


def _flatten(steps: list[Step]) -> list[Step]:
    out: list[Step] = []
    for st in steps:
        out.extend(_flatten(st.parallel or []) if st.kind == "parallel" else [st])
    return out


def _commands_device(steps: list[Step], device: str) -> bool:
    return any(st.kind == "command" and st.device == device for st in _flatten(steps))


def _forced(steps: list[Step], device: str | None) -> list[Step]:
    """Copy of a start sequence for Fix: commands get force=True (so "already on" isn't
    skipped) and never stop the run. With a device, keep only its commands and waits."""
    out: list[Step] = []
    for st in steps:
        if st.kind == "parallel":
            kids = _forced(st.parallel or [], device)
            if len(kids) == 1:
                out.append(kids[0])
            elif kids:
                out.append(st.model_copy(update={"parallel": kids, "continue_on_error": True}))
        elif st.kind == "command":
            if device is None or st.device == device:
                out.append(st.model_copy(update={"args": {**st.args, "force": True}, "continue_on_error": True,
                                                  "when": st.when if device is None else None}))
        elif st.kind == "wait_for":
            if device is None or st.wait_for.device == device:  # type: ignore[union-attr]
                out.append(st.model_copy(update={"continue_on_error": True}))
        elif device is None:                                    # delays only make sense in the full run
            out.append(st)
    return out


class RoomEngine:
    def __init__(self, room: str, owner: "ActivityEngine") -> None:
        self.room = room
        self.owner = owner
        self.config = owner.config
        self.devices = owner.devices
        self.bus = owner.bus
        self.current: str | None = None
        self.status = "idle"  # idle | starting | active | stopping | error
        self.error: str | None = None
        self.steps: list[dict[str, Any]] = []
        self.phase: str | None = None
        self.started_at: float | None = None
        self.run_id = 0
        self._task: asyncio.Task | None = None
        self._lock = asyncio.Lock()

    def _save_state(self) -> None:
        self.owner.save_state()

    # -- public API ------------------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        return {
            "room": self.room,
            "current": self.current,
            "status": self.status,
            "phase": self.phase,
            "error": self.error,
            "steps": self.steps,
            "started_at": self.started_at,
            "run": self.run_id,
        }

    @property
    def busy(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self, act: Activity) -> asyncio.Task:
        async with self._lock:
            await self._cancel_running()
            prev = self._activity_or_none(self.current)
            self._task = asyncio.create_task(self._run_start(act, prev), name=f"activity:{act.id}")
            return self._task

    async def stop(self) -> asyncio.Task | None:
        async with self._lock:
            await self._cancel_running()
            act = self._activity_or_none(self.current)
            if act is None:
                self._set_status("idle", None)
                return None
            self._task = asyncio.create_task(self._run_stop(act), name=f"stop:{act.id}")
            return self._task

    async def all_off(self, device_ids: list[str]) -> asyncio.Task:
        async with self._lock:
            await self._cancel_running()
            self._task = asyncio.create_task(self._run_all_off(device_ids), name=f"all-off:{self.room or 'house'}")
            return self._task

    async def cancel(self) -> None:
        async with self._lock:
            await self._cancel_running()
            if self.status in ("starting", "stopping"):
                self._set_status("error", self.current, error="cancelled")

    # -- internals -------------------------------------------------------------

    def _activity_or_none(self, activity_id: str | None) -> Activity | None:
        if not activity_id:
            return None
        try:
            return self.config.activity(activity_id)
        except KeyError:
            return None

    async def _cancel_running(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self.bus.log("previous sequence cancelled", "warning")

    def _set_status(self, status: str, current: str | None, *, error: str | None = None, phase: str | None = None) -> None:
        self.status, self.current, self.error = status, current, error
        if phase is not None or status in ("idle", "active"):
            self.phase = phase
        self.owner.last_room = self.room
        self.bus.publish("activity_status", **self.snapshot())

    def _name(self, device_id: str) -> str:
        try:
            return self.config.device(device_id).display_name
        except KeyError:
            return device_id

    def _label(self, step: Step) -> str:
        if step.label:
            return step.label
        if step.kind == "command":
            nice = step.command.replace("_", " ")  # type: ignore[union-attr]
            arg = ", ".join(str(v) for k, v in step.args.items() if k != "force")
            return f"{self._name(step.device)}: {nice}" + (f" → {arg}" if arg else "")  # type: ignore[arg-type]
        if step.kind == "wait_for":
            w = step.wait_for
            target = w.in_ if w.in_ is not None else w.equals  # type: ignore[union-attr]
            return f"Waiting for {self._name(w.device)} ({w.key} = {target})"  # type: ignore[union-attr]
        return step.describe()

    def _begin(self, phase: str, act_id: str | None) -> None:
        self.steps = []
        self.phase = phase
        self.started_at = time.time()
        self.run_id += 1

    def _emit(self, act_id: str | None, index: str, label: str, status: str, **extra: Any) -> None:
        entry = next((s for s in self.steps if s["index"] == index), None)
        if entry is None:
            entry = {"index": index, "label": label}
            self.steps.append(entry)
        entry.update(status=status, **extra)
        self.bus.publish("step", activity=act_id, room=self.room, phase=self.phase, run=self.run_id, **entry)

    async def _wait_for(self, step: Step) -> None:
        w = step.wait_for
        assert w is not None
        driver = self.devices.get(w.device)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + w.timeout
        while True:
            if w.matches(driver.state.get(w.key)):
                return
            if loop.time() >= deadline:
                raise ActivityError(
                    f"timed out after {w.timeout:g}s (last {w.key} = {driver.state.get(w.key)!r})"
                )
            if driver.can_read_state:
                try:
                    await self.devices.refresh(w.device)
                except Exception:
                    pass
                if w.matches(driver.state.get(w.key)):
                    return
            await asyncio.sleep(w.interval)

    async def _exec(self, step: Step, index: str, act_id: str | None) -> None:
        label = self._label(step)
        if step.when is not None:
            try:
                value = self.devices.get(step.when.device).state.get(step.when.key)
            except DriverError:
                value = None
            if not step.when.matches(value):
                self._emit(act_id, index, label, "skipped", reason="condition not met")
                return

        if step.kind == "command" and step.command == "power_off":
            user = self.owner.used_elsewhere(step.device, self.room)  # type: ignore[arg-type]
            if user:
                self._emit(act_id, index, label, "skipped", reason=f"in use by {user}")
                return

        self._emit(act_id, index, label, "running")
        last: Exception | None = None
        for attempt in range(step.retries + 1):
            try:
                if step.kind == "command":
                    res = await self.devices.execute(step.device, step.command, step.args)  # type: ignore[arg-type]
                    if res.get("skipped"):
                        self._emit(act_id, index, label, "skipped", reason=res.get("reason"))
                        return
                elif step.kind == "delay":
                    await asyncio.sleep(step.delay)  # type: ignore[arg-type]
                elif step.kind == "wait_for":
                    await self._wait_for(step)
                elif step.kind == "parallel":
                    results = await asyncio.gather(
                        *(self._exec(child, f"{index}.{i + 1}", act_id) for i, child in enumerate(step.parallel or [])),
                        return_exceptions=True,
                    )
                    errors = [r for r in results if isinstance(r, BaseException)]
                    for r in errors:
                        if isinstance(r, asyncio.CancelledError):
                            raise r
                    if errors:
                        raise ActivityError("; ".join(str(e) for e in errors))
                self._emit(act_id, index, label, "ok")
                return
            except asyncio.CancelledError:
                self._emit(act_id, index, label, "cancelled")
                raise
            except Exception as e:  # driver errors, timeouts, bad args...
                last = e
                if attempt < step.retries:
                    self._emit(act_id, index, label, "retrying", error=str(e), attempt=attempt + 1)
                    await asyncio.sleep(step.retry_delay)
        self._emit(act_id, index, label, "failed", error=str(last))
        if step.continue_on_error:
            self.bus.log(f"{label}: {last} (continuing)", "warning", activity=act_id)
            return
        raise ActivityError(f"{label}: {last}")

    async def _run_steps(self, steps: list[Step], act_id: str | None, offset: int = 0) -> None:
        for i, step in enumerate(steps):
            await self._exec(step, str(offset + i + 1), act_id)

    def _power_off_steps(self, device_ids: list[str]) -> list[Step]:
        out = []
        for d in device_ids:
            drv = self.devices.drivers.get(d)
            if drv is not None and "power_off" in drv.commands():
                out.append(Step(device=d, command="power_off", continue_on_error=True))
        return out

    # -- fix --------------------------------------------------------------------
    # Like a universal remote's Help button: something didn't turn on or didn't switch input,
    # so send that device's start commands again, without the "it's already on" shortcut.

    def fix_devices(self, act: Activity) -> list[str]:
        """Every device the activity involves: its start steps and uses, plus the devices
        picked for its remote (volume, playback, navigation) and its quick buttons, which
        may not be turned on by any step (an amp chosen only as the volume device)."""
        seen = dict.fromkeys(act.devices())
        for d in (act.controls.volume, act.controls.transport, act.controls.navigation, *(b.device for b in act.buttons)):
            if d:
                seen.setdefault(d, None)
        return [d for d in seen if d in self.devices.drivers]

    def _fix_steps(self, act: Activity, device: str | None) -> list[Step]:
        """What Fix sends: the start commands again (forced), or for a device the start
        sequence never commands, a forced power on."""
        steps = _forced(act.start, device)
        targets = [device] if device else self.fix_devices(act)
        for d in targets:
            if d is None or (device is None and d in act.devices() and _commands_device(act.start, d)):
                continue
            if not _commands_device(steps, d) and "power_on" in self.devices.drivers[d].commands():
                steps.append(Step(device=d, command="power_on", args={"force": True}, continue_on_error=True))
        return steps

    def fix_plan(self, act: Activity) -> list[dict[str, Any]]:
        """Per device: what Fix would resend, in order, and every command it has (to send one
        on its own: a learned IR code, say)."""
        out = []
        for d in self.fix_devices(act):
            steps = self._fix_steps(act, d)
            labels = [self._label(st) for st in _flatten(steps) if st.kind in ("command", "wait_for")]
            drv = self.devices.drivers[d]
            out.append({
                "device": d, "name": self._name(d), "steps": labels,
                "commands": [c for c in drv.commands() if c not in ("sync_state", "refresh")],
                "power": drv.state.get("power"),
                "assumed": "sync_state" in drv.commands(),     # one-way (IR): Marquee only guesses on/off
            })
        return out

    async def fix(self, act: Activity, device: str | None = None) -> asyncio.Task:
        async with self._lock:
            if self.current != act.id or self.status not in ("active", "error"):
                raise ActivityError(f"{act.name} isn't running" + (f" in {self.room}" if self.room else ""))
            if self.busy:
                raise ActivityError("wait for the current steps to finish")
            if device is not None and device not in self.fix_devices(act):
                raise ActivityError(f"{act.name} doesn't use '{device}'")
            if not [st for st in _flatten(self._fix_steps(act, device)) if st.kind == "command"]:
                raise ActivityError(f"nothing to resend for {self._name(device) if device else act.name}: "
                                    "send one of its commands instead")
            self._task = asyncio.create_task(self._run_fix(act, device), name=f"fix:{act.id}")
            return self._task

    async def _run_fix(self, act: Activity, device: str | None) -> None:
        what = self._name(device) if device else act.name
        steps = self._fix_steps(act, device)
        self._begin("fix", act.id)
        self.phase = "fix"
        self.bus.publish("activity_status", **self.snapshot())
        self.bus.log(f"Fixing {what}: sending its start commands again", activity=act.id)
        try:
            await self._run_steps(steps, act.id)
        except asyncio.CancelledError:
            self._set_status("active", act.id, phase=None)
            raise
        except Exception as e:      # continue_on_error is set on every step; this is a safety net
            self.bus.log(f"Fix {what}: {e}", "error", activity=act.id)
        failed = [s for s in self.steps if s.get("status") == "failed"]
        if failed:
            self._set_status("error", act.id, error=f"Fix didn't work for: {', '.join(s['label'] for s in failed)}")
            self.bus.log(f"Fix {what}: {len(failed)} step(s) still failing", "error", activity=act.id)
        else:
            self._set_status("active", act.id)
            self.bus.log(f"Fixed {what}", activity=act.id)

    async def _run_start(self, act: Activity, prev: Activity | None) -> None:
        self._begin("start", act.id)
        self._set_status("starting", act.id, phase="start")
        self.bus.log(f"Starting activity: {act.name}", activity=act.id)
        for d in act.devices():
            user = self.owner.used_elsewhere(d, self.room)
            if user:
                self.bus.log(f"{self._name(d)} is also in use by {user}; {act.name} will take it over",
                             "warning", activity=act.id)
        try:
            offset = 0
            if prev is not None and prev.id != act.id:
                keep = set(act.devices())
                unneeded = [d for d in reversed(prev.devices()) if d not in keep]
                offs = self._power_off_steps(unneeded)
                if offs:
                    await self._exec(Step(parallel=offs, label=f"Turn off devices not used by {act.name}",
                                          continue_on_error=True), "0", act.id)
            await self._run_steps(act.start, act.id, offset)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self._set_status("error", act.id, error=str(e))
            self._save_state()
            self.bus.log(f"Activity '{act.name}' failed: {e}", "error", activity=act.id)
            return
        self._set_status("active", act.id)
        self._save_state()
        self.bus.log(f"Activity ready: {act.name}", activity=act.id)

    async def _run_stop(self, act: Activity) -> None:
        self._begin("stop", act.id)
        self._set_status("stopping", act.id, phase="stop")
        self.bus.log(f"Stopping activity: {act.name}", activity=act.id)
        steps = act.stop if act.stop is not None else self._power_off_steps(list(reversed(act.devices())))
        try:
            await self._run_steps(steps, act.id)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self._set_status("error", act.id, error=str(e))
            self.bus.log(f"Stopping '{act.name}' failed: {e}", "error", activity=act.id)
            return
        self._set_status("idle", None)
        self._save_state()
        self.bus.log(f"Activity stopped: {act.name}", activity=act.id)

    async def _run_all_off(self, device_ids: list[str]) -> None:
        where = "everything" if self.room in ("", ALL) else self.room
        self._begin("all_off", None)
        self._set_status("stopping", self.current, phase="all_off")
        self.bus.log(f"Turning off {where}")
        ids = [d for d in device_ids if "power" in getattr(self.devices.drivers.get(d), "capabilities", ())]
        offs = self._power_off_steps(ids)
        try:
            if offs:
                await self._exec(Step(parallel=offs, label=f"Power off {where}", continue_on_error=True), "1", None)
        except asyncio.CancelledError:
            raise
        self._set_status("idle", None)
        self._save_state()
        self.bus.log(f"{where[0].upper() + where[1:]} off")


class ActivityEngine:
    """One RoomEngine per room. Room-less calls (old API clients, tests) act on the room
    that changed last, or on every room where that's what "everything" means."""

    def __init__(self, config: AppConfig, devices: DeviceManager, bus: EventBus, data_dir: str | Path) -> None:
        self.config = config
        self.devices = devices
        self.bus = bus
        self.rooms: dict[str, RoomEngine] = {}
        self.last_room = ""
        self._state_file = Path(data_dir) / "state.json"

    def room(self, name: str | None) -> RoomEngine:
        key = (name or "").strip()
        if key not in self.rooms:
            self.rooms[key] = RoomEngine(key, self)
        return self.rooms[key]

    def room_of(self, act: Activity) -> str:
        return self.config.activity_room(act)

    # -- who's using what ------------------------------------------------------

    def used_elsewhere(self, device_id: str, room: str) -> str | None:
        """Name of a running activity in another room that uses this device, if any."""
        if room == ALL:
            return None
        for r, eng in self.rooms.items():
            if r in (room, ALL) or eng.current is None or eng.status not in ("active", "starting"):
                continue
            act = eng._activity_or_none(eng.current)
            if act is not None and device_id in act.devices():
                return f"{act.name}" + (f" ({r})" if r else "")
        return None

    def running(self) -> dict[str, str]:
        """room -> running (or failed) activity id."""
        return {r: e.current for r, e in self.rooms.items() if e.current and r != ALL}

    # -- persistence -----------------------------------------------------------

    def load_state(self) -> None:
        try:
            data = json.loads(self._state_file.read_text())
        except (OSError, ValueError):
            return
        current = dict(data.get("rooms") or {})
        if not current and data.get("current"):            # state.json from before rooms
            current = {"": data["current"]}
        self.restore(current.values())

    def restore(self, activity_ids) -> None:
        """Mark activities as running (after a restart or config reload), each in its room."""
        for aid in activity_ids:
            try:
                act = self.config.activity(aid)
            except KeyError:
                continue
            eng = self.room(self.room_of(act))
            eng.current, eng.status = act.id, "active"

    def save_state(self) -> None:
        try:
            self._state_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._state_file.with_suffix(".tmp")
            tmp.write_text(json.dumps({"rooms": self.running(), "saved": time.time()}))
            tmp.replace(self._state_file)
        except OSError as e:
            log.warning("could not save state: %s", e)

    # -- public API ------------------------------------------------------------

    def snapshot(self, room: str | None = None) -> dict[str, Any]:
        """One room's status (default: the room that changed last), plus every room's."""
        key = self.last_room if room is None else room.strip()
        snap = self.room(key).snapshot()
        snap["rooms"] = {r: e.snapshot() for r, e in self.rooms.items() if r != ALL}
        return snap

    @property
    def current(self) -> str | None:
        return self.room(self.last_room).current

    @property
    def status(self) -> str:
        return self.room(self.last_room).status

    @property
    def error(self) -> str | None:
        return self.room(self.last_room).error

    @property
    def steps(self) -> list[dict[str, Any]]:
        return self.room(self.last_room).steps

    @property
    def busy(self) -> bool:
        return any(e.busy for e in self.rooms.values())

    async def start(self, activity_id: str) -> asyncio.Task:
        try:
            act = self.config.activity(activity_id)
        except KeyError:
            raise ActivityError(f"unknown activity '{activity_id}'") from None
        eng = self.room(self.room_of(act))
        self.last_room = eng.room
        return await eng.start(act)

    async def stop(self, room: str | None = None) -> asyncio.Task | None:
        if room is not None:
            self.last_room = room.strip()
            return await self.room(room).stop()
        task = None                                         # no room: stop every room
        for eng in list(self.rooms.values()):
            if eng.current and eng.room != ALL:
                task = await eng.stop()
        return task

    async def cancel(self, room: str | None = None) -> None:
        targets = [self.room(room)] if room is not None else list(self.rooms.values())
        for eng in targets:
            await eng.cancel()

    def fix_plan(self, activity_id: str) -> list[dict[str, Any]]:
        act = self._act(activity_id)
        return self.room(self.room_of(act)).fix_plan(act)

    async def fix(self, activity_id: str, device: str | None = None) -> asyncio.Task:
        act = self._act(activity_id)
        eng = self.room(self.room_of(act))
        self.last_room = eng.room
        return await eng.fix(act, device)

    def _act(self, activity_id: str) -> Activity:
        try:
            return self.config.activity(activity_id)
        except KeyError:
            raise ActivityError(f"unknown activity '{activity_id}'") from None

    async def all_off(self, room: str | None = None) -> asyncio.Task:
        """Turn off one room (its devices and whatever its activity uses), or the whole house."""
        if room is None or room.strip() == ALL or (room.strip() == "" and not self.config.room_names()):
            for eng in list(self.rooms.values()):
                await eng.cancel()
                if eng.room != ALL and (eng.current or eng.status != "idle"):
                    eng._set_status("idle", None)
            eng = self.room(ALL)
            self.last_room = ALL
            return await eng.all_off(list(self.devices.drivers))
        key = room.strip()
        eng = self.room(key)
        ids = [d.id for d in self.config.devices if (d.room or "").strip() == key]
        act = eng._activity_or_none(eng.current)
        if act is not None:
            ids += [d for d in act.devices() if d not in ids]
        self.last_room = key
        return await eng.all_off(ids)
