"""Sonos driver against a simulated SoCo speaker (Ray soundbar and Play:1)."""

import pytest

from marquee.config import DeviceConfig
from marquee.drivers import get_driver_class
from marquee.drivers.base import DriverError


class FakeRes:
    def __init__(self, uri):
        self.uri = uri


class FakeFavorite:
    def __init__(self, title, uri):
        self.title = title
        self.resources = [FakeRes(uri)] if uri else []
        self.resource_meta_data = f"<meta>{title}</meta>"
        self.reference = f"ref:{title}"

    def get_uri(self):
        return self.resources[0].uri


class FakeLibrary:
    def __init__(self, favs):
        self.favs = favs

    def get_sonos_favorites(self):
        return self.favs


class FakeGroup:
    def __init__(self, coordinator):
        self.coordinator = coordinator


class FakeSpeaker:
    def __init__(self, name, soundbar):
        self.player_name = name
        self.is_soundbar = soundbar
        self.volume = 20
        self.mute = False
        self.night_mode = False
        self.dialog_mode = False
        self.transport = "STOPPED"
        self.track = {"title": "", "artist": "", "album": "", "album_art": "", "position": "0:00:00", "duration": "0:00:00"}
        self.media = {"channel": ""}
        self.is_playing_tv = False
        self.is_playing_line_in = False
        self.queue = []
        self.calls = []
        self.group = FakeGroup(self)
        self.all_zones = [self]
        self.music_library = FakeLibrary([
            FakeFavorite("Morning Jazz", "x-rincon-cpcontainer:1006206cspotify%3aplaylist"),
            FakeFavorite("WNYC", "x-sonosapi-stream:s21606?sid=254"),
        ])

    def set_relative_volume(self, delta):
        self.volume = max(0, min(100, self.volume + delta))
        return self.volume

    def get_current_transport_info(self):
        return {"current_transport_state": self.transport}

    def get_current_track_info(self):
        return dict(self.track)

    def get_current_media_info(self):
        return dict(self.media)

    def switch_to_tv(self):
        self.calls.append("tv")
        self.is_playing_tv = True
        self.transport = "PLAYING"

    def switch_to_line_in(self):
        raise Exception("no line-in")

    def play(self):
        self.calls.append("play")
        self.transport = "PLAYING"

    def pause(self):
        self.calls.append("pause")
        self.transport = "PAUSED_PLAYBACK"

    def next(self):
        self.calls.append("next")

    def previous(self):
        self.calls.append("previous")

    def seek(self, position):
        self.calls.append(("seek", position))

    def play_uri(self, uri, meta, start=True):
        self.calls.append(("play_uri", uri))
        self.is_playing_tv = False
        self.transport = "PLAYING"
        self.media = {"channel": "WNYC"}

    def add_to_queue(self, ref):
        self.queue.append(ref)
        return len(self.queue)

    def play_from_queue(self, index):
        self.calls.append(("play_from_queue", index, self.queue[index]))
        self.is_playing_tv = False
        self.transport = "PLAYING"

    def join(self, other):
        self.group = FakeGroup(other)

    def unjoin(self):
        self.group = FakeGroup(self)


def sonos(name="Guest Room", soundbar=True, **opts):
    d = get_driver_class("sonos")(DeviceConfig(id="ray", type="sonos", host="10.0.0.60", **opts))
    sp = FakeSpeaker(name, soundbar)
    d._make_speaker = lambda host: sp
    return d, sp


async def test_ray_tv_input_and_volume_slider():
    d, sp = sonos()
    await d.refresh()
    assert d.state["volume"] == 20 and d.state["muted"] is False and d.state["online"] is True
    assert d.state["night_mode"] is False and d.state["speech_enhance"] is False
    assert d.describe()["volume_range"] == {"min": 0, "max": 100, "step": 1}
    assert await d.list_inputs() == [{"code": "tv", "name": "TV"}]
    await d.execute("set_input", input="tv")
    assert "tv" in sp.calls and d.state["input"] == "tv" and d.state["media_title"] == "TV"
    assert d.state["media_position"] is None                  # nothing to scrub on TV audio
    await d.execute("set_volume", level=35)
    assert sp.volume == 35
    await d.execute("volume_up")
    assert sp.volume == 37                                     # volume_step 2, like the app
    await d.execute("night_mode", on=True)
    await d.execute("speech_enhance", on=True)
    assert sp.night_mode and sp.dialog_mode
    await d.execute("mute_toggle")
    assert sp.mute is True


async def test_max_volume_is_a_hard_limit():
    d, sp = sonos(max_volume=40)
    await d.refresh()
    await d.execute("set_volume", level=90)
    assert sp.volume == 40
    sp.volume = 39
    await d.refresh()
    await d.execute("volume_up", steps=3)
    assert sp.volume == 40
    assert d.describe()["volume_range"]["max"] == 40


async def test_play1_favorites_now_playing_and_scrub():
    d, sp = sonos("Bathroom", soundbar=False)
    await d.refresh()
    assert "night_mode" not in d.state
    assert d.command_args()["play_favorite"][0]["choices"] == ["Morning Jazz", "WNYC"]
    # radio streams play directly
    await d.execute("play_favorite", name="wnyc")
    assert ("play_uri", "x-sonosapi-stream:s21606?sid=254") in sp.calls
    assert d.state["media_title"] == "WNYC" and d.state["media_state"] == "playing"
    # playlists are queued and played from where they landed
    await d.execute("play_favorite", name="Morning Jazz")
    assert ("play_from_queue", 0, "ref:Morning Jazz") in sp.calls
    with pytest.raises(DriverError, match="no Sonos Favorite"):
        await d.execute("play_favorite", name="Nope")
    sp.track = {"title": "So What", "artist": "Miles Davis", "album": "Kind of Blue",
                "album_art": "http://10.0.0.61:1400/getaa?u=x", "position": "0:01:30", "duration": "0:09:22"}
    await d.refresh()
    s = d.state
    assert s["media_title"] == "So What" and s["media_subtitle"] == "Miles Davis · Kind of Blue"
    assert s["media_position"] == 90 and s["media_duration"] == 562 and s["artwork_id"]
    await d.execute("set_position", position=200)
    assert ("seek", "0:03:20") in sp.calls
    await d.execute("play_pause")
    assert sp.calls[-1] == "pause"


async def test_grouping_sends_playback_to_the_coordinator():
    d, sp = sonos("Bathroom", soundbar=False)
    guest = FakeSpeaker("Guest Room", True)
    sp.all_zones = [sp, guest]
    await d.refresh()
    assert d.command_args()["join"][0]["choices"] == ["Guest Room"]
    await d.execute("join", speaker="guest room")
    assert d.state["grouped_with"] == "Guest Room"
    await d.execute("next")
    assert "next" in guest.calls and "next" not in sp.calls
    await d.execute("unjoin")
    assert d.state["grouped_with"] is None


async def test_unreachable_speaker_goes_offline():
    d, sp = sonos()

    def boom():
        raise OSError("No route to host")

    sp.get_current_transport_info = boom
    with pytest.raises(DriverError, match="Can't reach Sonos at 10.0.0.60"):
        await d.refresh()
    assert d.state["online"] is False


def test_on_off_argument_keys_load_from_yaml():
    """`args: {on: true}` (as the app writes it) must load with an "on" key, not True."""
    from marquee.config import parse_config

    cfg = parse_config("""
devices:
  - {id: ray, type: sonos, host: 10.0.0.60}
activities:
  - id: tv
    name: TV
    start:
      - {device: ray, command: mute, args: {on: false}}
    buttons:
      - label: Night mode
        device: ray
        command: night_mode
        args:
          on: true
""", env={})
    act = cfg.activities[0]
    assert act.buttons[0].args == {"on": True}
    assert act.start[0].args == {"on": False}
