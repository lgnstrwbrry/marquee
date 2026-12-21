"""Sonos speakers and soundbars over the local network (UPnP on port 1400, via SoCo).

No Sonos account or cloud: Marquee talks to the speaker directly, the same way the Sonos
app does on your Wi-Fi. Works with S1 and S2. Give each speaker a fixed IP (DHCP
reservation); you'll find it in the Sonos app under Settings > System > About my system.

Config::

    - id: ray
      type: sonos
      host: 192.168.1.60
      room: Guest room
    - id: bathroom_speaker
      type: sonos
      host: 192.168.1.61

What you get
* Volume (0-100, so the remote's slider works), mute, play/pause/next/previous, scrubbing,
  and Now Playing with album art.
* ``set_input tv`` on soundbars (Ray, Beam, Arc...) switches to the TV's audio, so a TV
  activity can make the soundbar its volume device. ``line_in`` on speakers that have one.
* ``play_favorite <name>``: anything you've saved under Sonos Favorites in the Sonos app
  (Spotify playlists, radio stations, albums). The app offers them as a list.
* Soundbars: ``night_mode`` and ``speech_enhance`` on/off.
* ``join <speaker>`` / ``unjoin`` for grouping (the other speaker's Sonos room name or IP).

Playback commands go to the group's coordinator automatically, as the Sonos app does.
Sonos speakers are always on, so there is no power command; ``stop`` pauses.
Volume buttons move ``volume_step`` (default 2) per press, like the Sonos app.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import httpx

from .base import Driver, DriverError

log = logging.getLogger(__name__)

try:  # optional dependency: pip install "marquee[sonos]"
    import soco
    from soco.exceptions import SoCoException, SoCoUPnPException
except ImportError:  # pragma: no cover - reported when the device starts
    soco = None
    SoCoException = SoCoUPnPException = Exception  # type: ignore[assignment,misc]

STATES = {"PLAYING": "playing", "PAUSED_PLAYBACK": "paused", "STOPPED": "idle", "TRANSITIONING": "playing"}
# Favourites that are streams (radio): play directly. Anything else (playlists, albums) is queued.
STREAMS = ("x-sonosapi-stream:", "x-sonosapi-radio:", "x-sonosapi-hls:", "x-sonosapi-hls-static:",
           "x-rincon-mp3radio:", "hls-radio:", "aac:", "x-sonos-http:", "pndrradio:")


def _hms(seconds: float) -> str:
    s = max(0, int(seconds))
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}"


def _secs(text: str | None) -> float | None:
    if not text or text in ("NOT_IMPLEMENTED", ""):
        return None
    try:
        parts = [float(p) for p in text.split(":")]
    except ValueError:
        return None
    total = 0.0
    for p in parts:
        total = total * 60 + p
    return total


class SonosDriver(Driver):
    type_name = "sonos"
    description = "Sonos speakers and soundbars (local network, no cloud)"
    capabilities = frozenset({"volume", "mute", "transport", "now_playing", "input"})
    options_schema = [
        {"key": "host", "label": "Speaker IP", "type": "host", "required": True,
         "help": "Sonos app > Settings > System > About my system"},
        {"key": "max_volume", "label": "Max volume (safety)", "type": "int", "default": 100},
        {"key": "volume_step", "label": "Volume step per press", "type": "int", "default": 2},
    ]
    input_presets = {"TV": "tv", "Line-in": "line_in"}
    input_help = "tv on soundbars (Ray, Beam, Arc); line_in on speakers with an input"
    setup_help = "Give the speaker a fixed IP. Nothing to pair: it's controlled on your network."

    def __init__(self, config) -> None:
        super().__init__(config)
        self.host = str(self.opt("host"))
        self.max_volume = int(self.opt("max_volume", 100))
        self._speaker = None
        self._favorites: list[Any] = []
        self._favorites_at = 0.0
        self._art: tuple[str, bytes, str] | None = None
        self._zone_names: list[str] = []
        self.client = httpx.AsyncClient(timeout=float(self.opt("timeout", 5)))

    async def stop(self) -> None:
        await self.client.aclose()

    # -- plumbing --------------------------------------------------------------

    def _make_speaker(self, host: str):
        if soco is None:
            raise DriverError('Sonos support isn\'t installed: pip install "marquee[sonos]"')
        return soco.SoCo(host)

    @property
    def speaker(self):
        if self._speaker is None:
            self._speaker = self._make_speaker(self.host)
        return self._speaker

    async def _run(self, fn, *args, **kwargs):
        """SoCo is synchronous: run it in a thread, map its errors, and track online/offline."""
        try:
            result = await asyncio.wait_for(asyncio.to_thread(fn, *args, **kwargs), float(self.opt("timeout", 5)) + 3)
        except DriverError:
            raise
        except SoCoUPnPException as e:
            self.update(online=True)
            raise DriverError(f"Sonos refused: {getattr(e, 'error_description', '') or e}") from e
        except (SoCoException, OSError, asyncio.TimeoutError, Exception) as e:  # requests errors too
            self.update(online=False)
            if isinstance(e, (OSError, asyncio.TimeoutError)):      # includes requests' connection errors
                log.debug("Sonos at %s", self.host, exc_info=e)
                raise DriverError(f"Can't reach Sonos at {self.host}. Is it plugged in, and is this still its address?") from e
            raise DriverError(f"Sonos at {self.host}: {type(e).__name__}: {e}") from e
        self.update(online=True)
        return result

    def _coordinator(self):
        """Playback goes to the group's coordinator; falls back to this speaker."""
        try:
            group = self.speaker.group
            return group.coordinator if group and group.coordinator else self.speaker
        except Exception:
            return self.speaker

    # -- state -------------------------------------------------------------------

    def _read(self) -> dict[str, Any]:
        sp = self.speaker
        out: dict[str, Any] = {"volume": sp.volume, "muted": bool(sp.mute)}
        co = self._coordinator()
        out["grouped_with"] = None if co is sp else co.player_name
        transport = co.get_current_transport_info().get("current_transport_state", "")
        track = co.get_current_track_info()
        media = co.get_current_media_info()
        tv, line_in = bool(co.is_playing_tv), bool(co.is_playing_line_in)
        out["input"] = "tv" if tv else "line_in" if line_in else "music"
        state = STATES.get(transport, "idle")
        title = track.get("title") or ""
        if tv:
            title, sub, state = "TV", None, "idle"            # TV audio: nothing to scrub
        elif line_in:
            title, sub = "Line-in", None
        else:
            station = media.get("channel") or ""
            artist, album = track.get("artist") or "", track.get("album") or ""
            if not title and station:
                title, station = station, ""
            sub = " · ".join(x for x in (artist, album or station) if x) or None
        if not title:
            state = "idle"
        out.update(
            media_title=title or None, media_subtitle=sub if title else None, media_app="Sonos" if title else None,
            media_state=state, media_position=_secs(track.get("position")) if title and not (tv or line_in) else None,
            media_duration=_secs(track.get("duration")) if title and not (tv or line_in) else None,
            media_updated_at=time.time(), artwork_url=(track.get("album_art") or None) if title and not tv else None,
        )
        if sp.is_soundbar:
            out["night_mode"] = bool(sp.night_mode)
            out["speech_enhance"] = bool(sp.dialog_mode)
        if not self.state.get("sonos_name"):
            out["sonos_name"] = sp.player_name
        return out

    async def refresh(self) -> None:
        values = await self._run(self._read)
        url = values.get("artwork_url")
        values["artwork_id"] = str(abs(hash(url))) if url else None
        values["playing"] = values.get("media_state") == "playing"
        self.update(**values)
        if time.time() - self._favorites_at > 300:      # keep the favourites list for pickers fresh
            try:
                await self.favorites(fresh=True)
            except DriverError:
                self._favorites_at = time.time()

    async def artwork(self) -> tuple[bytes, str] | None:
        url = self.state.get("artwork_url")
        if not url:
            return None
        if self._art and self._art[0] == url:
            return self._art[1], self._art[2]
        try:
            r = await self.client.get(url)
            r.raise_for_status()
        except httpx.HTTPError:
            return None
        ctype = r.headers.get("content-type", "image/jpeg").split(";")[0]
        if not ctype.startswith("image/"):
            return None
        self._art = (url, r.content, ctype)
        return r.content, ctype

    async def _after(self) -> None:
        await asyncio.sleep(0.3)
        try:
            await self.refresh()
        except DriverError:
            pass

    # -- volume ------------------------------------------------------------------

    def volume_range(self) -> dict[str, float] | None:
        return {"min": 0, "max": self.max_volume, "step": 1}

    async def cmd_volume_up(self, steps: int = 1) -> None:
        cur = self.state.get("volume")
        delta = int(steps) * int(self.opt("volume_step", 2))
        if cur is not None and cur + delta > self.max_volume:
            delta = max(0, self.max_volume - int(cur))
        vol = await self._run(self.speaker.set_relative_volume, delta)
        self.update(volume=vol)

    async def cmd_volume_down(self, steps: int = 1) -> None:
        vol = await self._run(self.speaker.set_relative_volume, -int(steps) * int(self.opt("volume_step", 2)))
        self.update(volume=vol)

    async def cmd_set_volume(self, level: int) -> None:
        level = max(0, min(int(round(float(level))), self.max_volume))
        await self._run(setattr, self.speaker, "volume", level)
        self.update(volume=level)

    async def cmd_mute(self, on: bool = True) -> None:
        await self._run(setattr, self.speaker, "mute", bool(on))
        self.update(muted=bool(on))

    async def cmd_mute_toggle(self) -> None:
        await self.cmd_mute(not self.state.get("muted"))

    # -- playback ----------------------------------------------------------------

    async def _transport(self, name: str, *args) -> None:
        await self._run(lambda: getattr(self._coordinator(), name)(*args))
        await self._after()

    async def cmd_play(self) -> None:
        await self._transport("play")

    async def cmd_pause(self) -> None:
        await self._transport("pause")

    async def cmd_play_pause(self) -> None:
        await self._transport("pause" if self.state.get("media_state") == "playing" else "play")

    async def cmd_stop(self) -> None:
        await self._transport("pause")

    async def cmd_next(self) -> None:
        await self._transport("next")

    async def cmd_previous(self) -> None:
        await self._transport("previous")

    async def cmd_set_position(self, position: float) -> None:
        """Jump to a point in the current track (seconds)."""
        await self._run(lambda: self._coordinator().seek(_hms(float(position))))
        self.update(media_position=float(position), media_updated_at=time.time())

    async def cmd_skip_forward(self, seconds: float = 10) -> None:
        await self.cmd_set_position(self._position_now() + float(seconds))

    async def cmd_skip_backward(self, seconds: float = 10) -> None:
        await self.cmd_set_position(max(0.0, self._position_now() - float(seconds)))

    def _position_now(self) -> float:
        pos = float(self.state.get("media_position") or 0)
        if self.state.get("media_state") == "playing" and self.state.get("media_updated_at"):
            pos += max(0.0, time.time() - float(self.state["media_updated_at"]))
        return pos

    # -- sources -----------------------------------------------------------------

    async def cmd_set_input(self, input: str) -> None:
        """tv (soundbars) or line_in."""
        code = self.resolve_input(input).lower().replace("-", "_").replace(" ", "_")
        if code == "tv":
            await self._run(self.speaker.switch_to_tv)
        elif code in ("line_in", "linein", "analog"):
            await self._run(self.speaker.switch_to_line_in)
        else:
            raise DriverError("Sonos inputs are tv (soundbars) and line_in; use play_favorite for music")
        self.update(input=input)
        await self._after()

    async def list_inputs(self) -> list[dict[str, str]]:
        sb = await self._run(lambda: self.speaker.is_soundbar)
        return [{"code": "tv", "name": "TV"}] if sb else []

    def _load_favorites(self) -> list[Any]:
        try:
            self._zone_names = sorted(z.player_name for z in (self.speaker.all_zones or []))
        except Exception:
            pass
        return list(self.speaker.music_library.get_sonos_favorites())

    async def favorites(self, fresh: bool = False) -> list[Any]:
        if fresh or not self._favorites or time.time() - self._favorites_at > 300:
            self._favorites = await self._run(self._load_favorites)
            self._favorites_at = time.time()
        return self._favorites

    def arg_choices(self, command: str, arg: str) -> list[str] | None:
        if command == "play_favorite":
            return [f.title for f in self._favorites] or None
        if command == "set_input":
            return ["tv", "line_in"]
        if command == "join":
            return [n for n in self._zone_names if n != self.state.get("sonos_name")] or None
        return super().arg_choices(command, arg)

    async def cmd_play_favorite(self, name: str) -> None:
        """A Sonos Favorite by name (save them in the Sonos app)."""
        favs = await self.favorites()
        want = name.strip().lower()
        fav = next((f for f in favs if f.title.lower() == want), None) \
            or next((f for f in favs if want in f.title.lower()), None)
        if fav is None:
            favs = await self.favorites(fresh=True)
            fav = next((f for f in favs if want in f.title.lower()), None)
        if fav is None:
            names = ", ".join(f.title for f in favs[:12]) or "none saved"
            raise DriverError(f"no Sonos Favorite called '{name}' (have: {names})")
        await self._run(self._play_favorite_sync, fav)
        await self._after()

    def _play_favorite_sync(self, fav) -> None:
        co = self._coordinator()
        uri = fav.get_uri() if fav.resources else ""
        if uri and uri.startswith(STREAMS):
            co.play_uri(uri, fav.resource_meta_data, start=True)
            return
        try:
            if uri and not uri.startswith("x-rincon-cpcontainer:"):
                co.play_uri(uri, fav.resource_meta_data, start=True)
                return
        except SoCoUPnPException:
            pass
        # playlists, albums and anything play_uri won't take: put it at the end of the queue
        # and play from there (the rest of the queue is left alone)
        pos = co.add_to_queue(fav.reference)
        co.play_from_queue(max(0, int(pos) - 1))

    # -- soundbar ----------------------------------------------------------------

    async def cmd_night_mode(self, on: bool = True) -> None:
        """Soundbars: quieter loud bits, clearer quiet ones."""
        await self._run(setattr, self.speaker, "night_mode", bool(on))
        self.update(night_mode=bool(on))

    async def cmd_speech_enhance(self, on: bool = True) -> None:
        """Soundbars: clearer dialogue."""
        await self._run(setattr, self.speaker, "dialog_mode", bool(on))
        self.update(speech_enhance=bool(on))

    # -- grouping ----------------------------------------------------------------

    async def cmd_join(self, speaker: str) -> None:
        """Join another speaker's group: its Sonos room name or IP."""
        target = await self._run(self._find_speaker, speaker)
        await self._run(self.speaker.join, target)
        await self._after()

    async def cmd_unjoin(self) -> None:
        await self._run(self.speaker.unjoin)
        await self._after()

    def _find_speaker(self, name: str):
        if name.replace(".", "").isdigit():
            return self._make_speaker(name)
        for sp in self.speaker.all_zones or []:
            if sp.player_name.lower() == name.strip().lower():
                return sp
        raise DriverError(f"no Sonos speaker called '{name}'")
