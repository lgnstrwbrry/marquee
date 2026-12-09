"""Zidoo Now Playing: status, library lookup, poster, seeking and chapters (simulated player)."""

import httpx

from marquee.config import DeviceConfig
from marquee.drivers import get_driver_class

POSTER = b"\xff\xd8\xff\xe0fakejpeg"


class FakeZidoo:
    def __init__(self):
        self.playing = {"status": 1, "path": "/mnt/media/Movies/Dune (2021).mkv", "title": "Dune (2021).mkv",
                        "currentPosition": 600_000, "duration": 9_360_000}
        self.calls: list[tuple[str, dict]] = []
        self.old_firmware = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        path, q = request.url.path, dict(request.url.params)
        self.calls.append((path, q))
        if path == "/ZidooControlCenter/getModel":
            return httpx.Response(200, json={"model": "Z9X"})
        if path == "/ZidooVideoPlay/getPlayStatus":
            if not self.playing:
                return httpx.Response(200, json={"status": 806})
            return httpx.Response(200, json={"status": 200, "video": self.playing})
        if path == "/ZidooPoster/v2/getAggregationOfFile":
            if "Dune" in q.get("path", ""):
                return httpx.Response(200, json={"type": 0, "movie": {"id": 42, "name": "Dune", "aggregation": {
                    "releaseDate": "2021-10-22", "tagLine": "Beyond fear, destiny awaits."}}})
            return httpx.Response(200, json={"type": 1, "season": {"id": 7, "aggregation": {"seasonNumber": 1, "tvName": "Severance"}},
                                             "episode": {"id": 70, "aggregation": {"episodeNumber": 3, "name": "In Perpetuity"}}})
        if path == "/ZidooPoster/v2/getPoster":
            return httpx.Response(200, content=POSTER, headers={"content-type": "image/jpeg"})
        if path == "/ZidooVideoPlay/seekTo":
            self.playing["currentPosition"] = int(q["positon"])
            return httpx.Response(200, json={"status": 200})
        if path == "/ZidooVideoPlay/changevideo" and self.old_firmware:
            return httpx.Response(200, json={"status": 404, "msg": "InvalidURL"})
        if path == "/ZidooVideoPlay/changevideo":
            self.playing["currentPosition"] += 300_000 if q["tag"] == "1" else -300_000
            return httpx.Response(200, json={"status": 200})
        if path == "/ZidooControlCenter/RemoteControl/sendkey":
            return httpx.Response(200, json={"status": 200})
        return httpx.Response(404)


def zidoo():
    fake = FakeZidoo()
    d = get_driver_class("zidoo")(DeviceConfig(id="zidoo", type="zidoo", host="10.0.0.85"))
    d.client = httpx.AsyncClient(transport=httpx.MockTransport(fake.handler))
    return d, fake


async def test_now_playing_movie_with_poster():
    d, fake = zidoo()
    await d.refresh()
    s = d.state
    assert s["media_title"] == "Dune" and s["media_subtitle"] == "2021 · Beyond fear, destiny awaits."
    assert s["media_state"] == "playing" and s["media_position"] == 600 and s["media_duration"] == 9360
    assert s["artwork_id"] == "42" and s["artwork_shape"] == "poster"
    assert "now_playing" in d.capabilities
    assert await d.artwork() == (POSTER, "image/jpeg")
    # one library lookup per file, not per poll
    await d.refresh()
    assert sum(p == "/ZidooPoster/v2/getAggregationOfFile" for p, _ in fake.calls) == 1


async def test_episode_title_and_nothing_playing():
    d, fake = zidoo()
    fake.playing.update(path="/mnt/media/TV/Severance/S01E03.mkv", status=2)
    await d.refresh()
    assert d.state["media_title"] == "Severance" and d.state["media_subtitle"] == "S1 E3 · In Perpetuity"
    assert d.state["media_state"] == "paused" and d.state["artwork_id"] == "7"
    fake.playing = None
    await d.refresh()
    assert d.state["media_title"] is None and d.state["media_state"] == "idle" and await d.artwork() is None


async def test_scrub_skip_and_chapters():
    d, fake = zidoo()
    await d.refresh()
    await d.execute("set_position", position=3600)
    assert ("/ZidooVideoPlay/seekTo", {"positon": "3600000"}) in fake.calls   # the API's spelling
    assert d.state["media_position"] == 3600
    await d.execute("next_chapter")
    assert ("/ZidooVideoPlay/changevideo", {"type": "1", "tag": "1"}) in fake.calls
    assert d.state["media_position"] == 3900
    await d.execute("previous_chapter")
    assert d.state["media_position"] == 3600
    d.state["media_state"] = "paused"                    # skip is relative to where it is now
    await d.execute("skip_forward")
    assert d.state["media_position"] == 3610
    assert {"menu", "pop_menu", "next_chapter", "previous_chapter", "set_position"} <= set(d.commands())


async def test_chapters_fall_back_to_keys_on_old_firmware():
    """Issue #12: firmware without changevideo answers "InvalidURL"; use Next/Previous instead."""
    d, fake = zidoo()
    fake.old_firmware = True
    await d.refresh()
    await d.execute("next_chapter")
    keys = [q.get("key") for p, q in fake.calls if p.endswith("/sendkey")]
    assert keys == ["Key.MediaNext"]
    await d.execute("previous_chapter")
    keys = [q.get("key") for p, q in fake.calls if p.endswith("/sendkey")]
    assert keys == ["Key.MediaNext", "Key.MediaPrev"]
    # the rejected endpoint is tried once, not on every press
    assert sum(p == "/ZidooVideoPlay/changevideo" for p, _ in fake.calls) == 1
