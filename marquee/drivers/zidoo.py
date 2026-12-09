"""Zidoo media players (Z9X, Z9X Pro/8K, Z10/Z20/Z30, UHD series) via the
Zidoo HTTP API on port 9529.

Power-on needs Wake-on-LAN (Ethernet only; RTD1619 models such as the Z9X
support it). Set ``wake_on_lan`` to the player's LAN MAC address. Power-off
uses standby by default, which keeps WOL working.

If commands are rejected, open the "Control Center" app on the Zidoo and turn
off validation for this controller (or accept the connection prompt once).

Now Playing (built-in video player): title, position and length from
getPlayStatus; the poster, movie/episode name and year from the Zidoo's own
poster library (getAggregationOfFile -> getPoster), so it needs the file to be
in the library (scraped). Scrubbing uses seekTo, chapters use changevideo
(type=1). Endpoints as used by the Home Assistant integration wizmo2/zidoo-player.

Config::

    - id: zidoo
      type: zidoo
      host: 192.168.1.85
      wake_on_lan: "80:0A:80:xx:xx:xx"
"""

from __future__ import annotations

import asyncio
import time
from typing import Any
from urllib.parse import quote

import httpx

from .base import Driver, DriverError


class _Rejected(DriverError):
    """The Zidoo answered, but said no (e.g. "InvalidURL" for an endpoint its firmware lacks)."""

KEYS = {
    "up": "Key.Up", "down": "Key.Down", "left": "Key.Left", "right": "Key.Right",
    "select": "Key.Ok", "back": "Key.Back", "home": "Key.Home", "menu": "Key.Menu", "info": "Key.Info",
    "play": "Key.MediaPlay", "pause": "Key.MediaPause", "play_pause": "Key.MediaPlay",
    "stop": "Key.MediaStop", "next": "Key.MediaNext", "previous": "Key.MediaPrev",
    "rewind": "Key.MediaBackward", "fast_forward": "Key.MediaForward",
    "subtitle": "Key.Subtitle", "audio": "Key.Audio", "pop_menu": "Key.PopMenu",
    "movies": "Key.movie", "music": "Key.music", "resolution": "Key.Resolution",
}


class ZidooDriver(Driver):
    type_name = "zidoo"
    description = "Zidoo media players (HTTP API, port 9529)"
    capabilities = frozenset({"power", "transport", "navigation", "now_playing"})
    options_schema = [{'key': 'host', 'label': 'Host / IP', 'type': 'host', 'required': True}, {'key': 'off_mode', 'label': 'Power off mode', 'type': 'select', 'choices': ['standby', 'poweroff'], 'default': 'standby', 'help': 'Standby keeps Wake-on-LAN working'}, {'key': 'wake_timeout', 'label': 'Wake timeout (s)', 'type': 'float', 'default': 45}]
    input_presets = {}
    input_help = ''
    setup_help = 'Use Ethernet and set the Wake-on-LAN MAC below.'


    def __init__(self, config) -> None:
        super().__init__(config)
        self.base = f"http://{self.opt('host')}:{int(self.opt('port', 9529))}"
        self.off_key = {"standby": "Key.PowerOn.Standby", "poweroff": "Key.PowerOn.Poweroff"}.get(
            str(self.opt("off_mode", "standby")).lower(), "Key.PowerOn.Standby")
        self.wake_timeout = float(self.opt("wake_timeout", 45))
        self.client = httpx.AsyncClient(timeout=float(self.opt("timeout", 3)))
        self._media_path: str | None = None          # file the library lookup below is for
        self._media_info: dict[str, Any] = {}
        self._artwork_cache: tuple[str, bytes, str] | None = None
        self._chapter_keys = False          # firmware without changevideo: use Next/Previous keys

    async def stop(self) -> None:
        await self.client.aclose()

    async def _get(self, path: str, **params) -> httpx.Response:
        try:
            r = await self.client.get(self.base + path, params=params or None)
            r.raise_for_status()
            return r
        except httpx.HTTPError as e:
            self.update(online=False)
            raise DriverError(f"Zidoo {path}: {e}") from e

    async def key(self, key: str) -> None:
        r = await self._get("/ZidooControlCenter/RemoteControl/sendkey", key=key)
        try:
            body = r.json()
            if isinstance(body, dict) and body.get("status") not in (None, 200, "200"):
                raise DriverError(f"Zidoo rejected {key}: {body}")
        except ValueError:
            pass
        self.update(online=True)

    async def _alive(self) -> bool:
        try:
            r = await self.client.get(self.base + "/ZidooControlCenter/getModel")
            r.raise_for_status()
            info = r.json()
            self.update(online=True, power="on", model=info.get("model"))
            return True
        except (httpx.HTTPError, ValueError):
            self.update(online=False, power="off")
            return False

    async def refresh(self) -> None:
        if not await self._alive():
            self._clear_media()
            return
        await self._play_status()

    # -- now playing ---------------------------------------------------------------

    STATES = {1: "playing", 2: "paused", 0: "idle"}

    async def _play_status(self) -> None:
        """Best effort: the built-in video player's state (nothing playing: status 806)."""
        try:
            r = await self.client.get(self.base + "/ZidooVideoPlay/getPlayStatus")
            data = r.json()
        except (httpx.HTTPError, ValueError):
            return
        video = (data.get("video") or {}) if isinstance(data, dict) and data.get("status") == 200 else {}
        path = video.get("path") or ""
        if not (path or video.get("title")):
            self._clear_media()
            return
        if path != self._media_path:
            self._media_path = path
            self._media_info = await self._library_info(path) if path else {}
        info = self._media_info
        state = self.STATES.get(video.get("status"), "idle")
        title = info.get("title") or video.get("title") or path.rsplit("/", 1)[-1]
        ms = lambda v: (float(v) / 1000.0) if isinstance(v, (int, float)) and v >= 0 else None  # noqa: E731
        self.update(
            title=title, playing=state == "playing",
            media_state=state, media_title=title, media_subtitle=info.get("subtitle"),
            media_app="Zidoo", media_position=ms(video.get("currentPosition")), media_duration=ms(video.get("duration")),
            media_updated_at=time.time(), artwork_id=str(info["id"]) if info.get("id") else None,
            artwork_shape="poster",
        )

    def _clear_media(self) -> None:
        if self.state.get("media_title") or self.state.get("media_state") not in (None, "idle"):
            self.update(title=None, playing=False, media_state="idle", media_title=None, media_subtitle=None,
                        media_position=None, media_duration=None, artwork_id=None)
        self._media_path = None

    async def _library_info(self, path: str) -> dict[str, Any]:
        """Movie / episode name, a subtitle line and the poster id from the poster library."""
        try:
            r = await self.client.get(self.base + "/ZidooPoster/v2/getAggregationOfFile?path=" + quote(path, safe=""))
            data = r.json()
        except (httpx.HTTPError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        movie, episode, season = data.get("movie"), data.get("episode"), data.get("season")
        agg = lambda x: (x or {}).get("aggregation") or {}  # noqa: E731
        out: dict[str, Any] = {}
        if episode:
            s_no, e_no = agg(season).get("seasonNumber"), agg(episode).get("episodeNumber")
            out["title"] = agg(season).get("tvName") or agg(episode).get("name")
            out["subtitle"] = " · ".join(str(x) for x in (
                f"S{s_no} E{e_no}" if s_no is not None and e_no is not None else None, agg(episode).get("name")) if x)
            out["id"] = (season or {}).get("id") or episode.get("id")      # the show's poster, not a still
        elif movie:
            out["title"] = movie.get("name") or agg(movie).get("title")
            year = str(agg(movie).get("releaseDate") or "")[:4]
            out["subtitle"] = " · ".join(x for x in (year if year.isdigit() else "", agg(movie).get("tagLine") or "") if x) or None
            out["id"] = movie.get("id")
        elif data.get("video"):
            out["id"] = data["video"].get("parentId")
        return out

    async def artwork(self) -> tuple[bytes, str] | None:
        art_id = self.state.get("artwork_id")
        if not art_id:
            return None
        if self._artwork_cache and self._artwork_cache[0] == art_id:
            return self._artwork_cache[1], self._artwork_cache[2]
        try:
            r = await self.client.get(self.base + "/ZidooPoster/v2/getPoster", params={"id": art_id, "w": 400, "h": 600})
            r.raise_for_status()
        except httpx.HTTPError:
            return None
        ctype = r.headers.get("content-type", "image/jpeg").split(";")[0]
        if not ctype.startswith("image/") or not r.content:
            return None
        self._artwork_cache = (art_id, r.content, ctype)
        return r.content, ctype

    async def _video(self, path: str, **params) -> None:
        r = await self._get(path, **params)
        try:
            body = r.json()
        except ValueError:
            body = None
        if isinstance(body, dict) and body.get("status") not in (None, 200, "200"):
            raise _Rejected(f"Zidoo {path.rsplit('/', 1)[-1]}: {body.get('msg') or body.get('status')}")
        await asyncio.sleep(0.3)
        await self._play_status()

    async def _chapter(self, tag: int, key: str) -> None:
        """changevideo (type=1) where the firmware has it; older firmware answers "InvalidURL",
        so use the player's own Next/Previous keys, which move by chapter during playback."""
        if not self._chapter_keys:
            try:
                return await self._video("/ZidooVideoPlay/changevideo", type=1, tag=tag)
            except _Rejected:
                self._chapter_keys = True
        await self.key(key)
        await asyncio.sleep(0.4)
        await self._play_status()

    def _position_now(self) -> float:
        pos = float(self.state.get("media_position") or 0)
        if self.state.get("media_state") == "playing" and self.state.get("media_updated_at"):
            pos += max(0.0, time.time() - float(self.state["media_updated_at"]))
        return pos

    async def cmd_set_position(self, position: float) -> None:
        """Jump to a point in the current video (seconds)."""
        await self._video("/ZidooVideoPlay/seekTo", positon=int(max(0.0, float(position)) * 1000))  # sic: "positon"

    async def cmd_skip_forward(self, seconds: float = 10) -> None:
        await self.cmd_set_position(self._position_now() + float(seconds))

    async def cmd_skip_backward(self, seconds: float = 10) -> None:
        await self.cmd_set_position(max(0.0, self._position_now() - float(seconds)))

    async def cmd_next_chapter(self) -> None:
        await self._chapter(1, KEYS["next"])

    async def cmd_previous_chapter(self) -> None:
        await self._chapter(0, KEYS["previous"])

    async def cmd_power_on(self) -> None:
        # Wake-on-LAN is sent by the DeviceManager; wait for the API to come up.
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.wake_timeout
        while not await self._alive():
            if loop.time() >= deadline:
                raise DriverError("Zidoo did not wake (check wake_on_lan MAC, Ethernet connection)")
            await asyncio.sleep(2)

    async def cmd_power_off(self) -> None:
        await self.key(self.off_key)
        self.update(power="off")

    async def cmd_keypress(self, key: str) -> None:
        """Any Zidoo key, e.g. Key.Subtitle"""
        await self.key(key if key.startswith("Key.") else f"Key.{key}")

    async def run_custom(self, command: str, **args):
        if command in KEYS:
            await self.key(KEYS[command])
            if command in ("play", "pause", "play_pause", "stop", "next", "previous", "rewind", "fast_forward"):
                await asyncio.sleep(0.4)
                await self._play_status()
            return None
        return await super().run_custom(command, **args)

    def extra_commands(self) -> list[str]:
        return list(KEYS)
