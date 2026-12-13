"""Simulated device for demos and tests. Behaves like a slow projector or AVR.

Config::

    - id: projector
      type: mock
      warmup: 8          # seconds in "warming"
      cooldown: 5
      inputs: {hdmi1: HDMI1, hdmi2: HDMI2}
      fail_commands: []  # commands that raise, to test error handling
"""

from __future__ import annotations

import asyncio

from .base import Driver, DriverError


class MockDriver(Driver):
    type_name = "mock"
    description = "Simulated device (demo/testing)"
    capabilities = frozenset({"power", "input", "volume", "mute", "transport", "navigation", "lighting"})
    options_schema = [{'key': 'warmup', 'label': 'Warm-up (s)', 'type': 'float', 'default': 0}, {'key': 'cooldown', 'label': 'Cool-down (s)', 'type': 'float', 'default': 0}, {'key': 'capabilities', 'label': 'Capabilities', 'type': 'yaml', 'help': 'list, e.g. [power, input]'}, {'key': 'commands', 'label': 'Extra commands', 'type': 'yaml', 'help': 'list of simulated command names'}]
    input_presets = {"HDMI 1": "HDMI1", "HDMI 2": "HDMI2", "HDMI 3": "HDMI3"}
    input_help = ''
    setup_help = ''


    def __init__(self, config) -> None:
        super().__init__(config)
        self.warmup = float(self.opt("warmup", 0))
        self.cooldown = float(self.opt("cooldown", 0))
        self.fail = set(self.opt("fail_commands", []) or [])
        caps = self.opt("capabilities", None)
        if caps:
            self.capabilities = frozenset(caps)  # type: ignore[misc]
        self.history: list[tuple[str, dict]] = []
        self._transition: asyncio.Task | None = None
        self.state.update(power="off", online=True)
        if "volume" in self.capabilities:
            self.state.update(volume=float(self.opt("volume", 40)), muted=False)

    def _record(self, cmd: str, **args) -> None:
        self.history.append((cmd, args))
        if cmd in self.fail:
            raise DriverError(f"simulated failure: {cmd}")

    def _transition_to(self, mid: str, final: str, seconds: float) -> None:
        if self._transition and not self._transition.done():
            self._transition.cancel()
        if seconds <= 0:
            self.update(power=final)
            return
        self.update(power=mid)

        async def finish() -> None:
            await asyncio.sleep(seconds)
            self.update(power=final)

        self._transition = asyncio.create_task(finish())

    async def stop(self) -> None:
        if self._transition:
            self._transition.cancel()

    async def cmd_power_on(self) -> None:
        self._record("power_on")
        if self.state["power"] in ("on", "warming"):
            return
        self._transition_to("warming", "on", self.warmup)

    async def cmd_power_off(self) -> None:
        self._record("power_off")
        if self.state["power"] in ("off", "cooling"):
            return
        self._transition_to("cooling", "off", self.cooldown)

    async def cmd_set_input(self, input: str) -> None:
        self._record("set_input", input=input)
        if self.state["power"] != "on":
            raise DriverError("device is not on")
        self.update(input=input)

    def volume_range(self) -> dict[str, float] | None:
        return {"min": 0, "max": 100, "step": 1}

    async def cmd_set_volume(self, level: float) -> None:
        self._record("set_volume", level=level)
        self.update(volume=float(level))

    async def cmd_volume_up(self, steps: int = 1) -> None:
        self._record("volume_up")
        self.update(volume=min(98.0, self.state.get("volume", 40.0) + 0.5 * int(steps)))

    async def cmd_volume_down(self, steps: int = 1) -> None:
        self._record("volume_down")
        self.update(volume=max(0.0, self.state.get("volume", 40.0) - 0.5 * int(steps)))

    async def cmd_mute(self, on: bool = True) -> None:
        self._record("mute", on=on)
        self.update(muted=bool(on))

    async def cmd_mute_toggle(self) -> None:
        await self.cmd_mute(not self.state.get("muted"))

    async def cmd_scene(self, scene: str) -> None:
        self._record("scene", scene=scene)
        self.update(power="on", scene=scene)

    async def cmd_brightness(self, level: float) -> None:
        self._record("brightness", level=level)
        self.update(power="on", brightness=level)

    # Simulated media player (Apple TV-like) for demos of the Remote screen.
    async def cmd_swipe(self, direction: str, distance: float = 1.0) -> None:
        self._record("swipe", direction=direction, distance=distance)

    async def cmd_text_set(self, text: str) -> None:
        self._record("text_set", text=text)
        self.update(keyboard_text=text)

    async def cmd_text_clear(self) -> None:
        self._record("text_clear")
        self.update(keyboard_text="")

    async def cmd_set_position(self, position: float) -> None:
        import time

        self._record("set_position", position=position)
        self.update(media_position=float(position), media_updated_at=time.time())

    async def apps(self) -> list[dict[str, str]]:
        return [{"id": k, "name": v} for k, v in (self.opt("apps", {}) or {}).items()]

    async def run_custom(self, command: str, **args):
        if command == "launch_app" and self.opt("now_playing", None):
            import time

            np = self.opt("now_playing")
            self._record(command, **args)
            self.update(media_title=np.get("title"), media_subtitle=np.get("subtitle"),
                        media_app=(self.opt("apps", {}) or {}).get(args.get("app"), args.get("app")),
                        media_duration=np.get("duration"), media_position=0.0, media_state="playing",
                        media_updated_at=time.time())
            return None
        if command == "play_pause" and self.state.get("media_title"):
            import time

            self._record(command)
            playing = self.state.get("media_state") == "playing"
            pos = (self.state.get("media_position") or 0) + (time.time() - (self.state.get("media_updated_at") or time.time()) if playing else 0)
            self.update(media_state="paused" if playing else "playing", media_position=pos, media_updated_at=time.time())
            return None
        if command in ("play", "pause", "play_pause", "up", "down", "left", "right", "select", "back", "home",
                       "launch_app", "rewind", "fast_forward"):
            self._record(command, **args)
            return None
        if command in (self.opt("commands", []) or []):  # extra simulated commands from config
            self._record(command, **args)
            if args:
                self.update(**{command: next(iter(args.values()))})
            return None
        return await super().run_custom(command, **args)

    def extra_commands(self) -> list[str]:
        return list(self.opt("commands", []) or []) + ["play", "pause", "play_pause", "up", "down", "left", "right", "select", "back", "home",
                "launch_app", "rewind", "fast_forward"]
