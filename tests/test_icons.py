import io
import re
import struct
import tarfile
import zlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from marquee.api import create_app
from marquee.icons import DEFAULT_DEVICE_ICONS, ICON_SET, sniff

WEB = Path(__file__).resolve().parent.parent / "marquee" / "web"


def tiny_png() -> bytes:
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    raw = b"\x00\xff\x00\x00"  # one red pixel
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


@pytest.fixture
def client(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(f"""server: {{data_dir: "{tmp_path / 'data'}"}}
devices:
  - {{id: pj, type: mock, poll_interval: 0}}
  - {{id: avr, type: mock, icon: receiver, poll_interval: 0}}
activities:
  - {{id: m, name: Movie, icon: popcorn, start: [{{device: pj, command: power_on}}]}}
""")
    with TestClient(create_app(cfg)) as c:
        yield c, tmp_path / "data"


def test_every_builtin_icon_is_drawn_and_every_default_exists():
    html = (WEB / "index.html").read_text()
    names = {i["name"] for i in ICON_SET}
    for n in names:
        assert f'id="a-{n}"' in html, n
    assert set(DEFAULT_DEVICE_ICONS.values()) <= names


def test_devices_and_activities_report_icons(client):
    c, _ = client
    devs = {d["id"]: d for d in c.get("/api/devices").json()}
    assert devs["pj"]["icon"] == "remote" and devs["avr"]["icon"] == "receiver"
    assert c.get("/api/activities").json()[0]["icon"] == "popcorn"
    schema = c.get("/api/config/schema").json()
    assert schema["default_device_icons"]["jvc"] == "projector"
    assert {"name": "popcorn", "label": "Popcorn", "group": "Watching"} in schema["icons"]


def test_upload_serve_delete(client):
    c, data = client
    png = tiny_png()
    r = c.post("/api/icons", content=png, headers={"Content-Type": "image/png"})
    assert r.status_code == 200
    icon = r.json()["icon"]
    assert re.fullmatch(r"custom:[0-9a-f]{16}\.png", icon)
    url = r.json()["url"]
    got = c.get(url)
    assert got.status_code == 200 and got.content == png
    assert got.headers["content-type"] == "image/png" and got.headers["x-content-type-options"] == "nosniff"
    assert [i["icon"] for i in c.get("/api/icons").json()] == [icon]

    # use it on a device, then it's in backups
    dev = next(d for d in c.get("/api/config").json()["devices"] if d["id"] == "pj")
    dev["icon"] = icon
    assert c.put("/api/config/devices/pj", json={"version": c.get("/api/config").json()["version"], "device": dev}).status_code == 200
    assert next(d for d in c.get("/api/devices").json() if d["id"] == "pj")["icon"] == icon
    names = tarfile.open(fileobj=io.BytesIO(c.get("/api/system/backup").content)).getnames()
    assert f"icons/{icon[7:]}" in names

    assert c.delete(f"/api/icons/{icon[7:]}").status_code == 200
    assert c.get(url).status_code == 404


@pytest.mark.parametrize("body", [
    b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
    b"<html><script>alert(1)</script></html>",
    b"GIF89a....",
    b"",
])
def test_rejects_non_images(client, body):
    c, _ = client
    assert c.post("/api/icons", content=body, headers={"Content-Type": "image/png"}).status_code == 422


def test_rejects_oversize_and_bad_names(client):
    c, _ = client
    big = tiny_png() + b"\x00" * (600 * 1024)
    assert c.post("/api/icons", content=big).status_code == 422
    for bad in ("..%2Fconfig.yaml", "x.svg", "0123456789abcdef.svg", "../../secrets.json"):
        assert c.get(f"/icons/{bad}").status_code == 404
    assert c.delete("/api/icons/..%2Fsecrets.json").status_code in (404, 405)


def test_sniff():
    assert sniff(tiny_png()) == "png"
    assert sniff(b"\xff\xd8\xff\xe0rest") == "jpg"
    assert sniff(b"RIFF\x00\x00\x00\x00WEBPVP8 ") == "webp"
    assert sniff(b"<svg") is None


def _png_size(data: bytes) -> tuple[int, int]:
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", data[16:24])


def test_home_screen_icons_are_served_without_a_token(tmp_path):
    """Phones fetch the manifest and touch icon without the access token, and need real PNGs to install."""
    cfg = tmp_path / "config.yaml"
    cfg.write_text(f'server: {{data_dir: "{tmp_path / "data"}", api_token: "s3cret-token"}}\ndevices: []\nactivities: []\n')
    with TestClient(create_app(cfg)) as c:
        r = c.get("/manifest.webmanifest")
        assert r.status_code == 200
        manifest = r.json()
        assert manifest["display"] == "standalone"
        pngs = [i for i in manifest["icons"] if i["type"] == "image/png"]
        assert {"192x192", "512x512"} <= {i["sizes"] for i in pngs}
        assert any(i["purpose"] == "maskable" for i in pngs)
        for icon in pngs:
            r = c.get(icon["src"])
            assert r.status_code == 200 and r.headers["content-type"] == "image/png", icon["src"]
            w, h = _png_size(r.content)
            assert f"{w}x{h}" == icon["sizes"], icon["src"]

        html = c.get("/").text
        touch = re.search(r'rel="apple-touch-icon" href="([^"]+)"', html).group(1)
        r = c.get("/" + touch)
        assert r.status_code == 200 and _png_size(r.content) == (180, 180)
        assert "apple-mobile-web-app-capable" in html and "mobile-web-app-capable" in html

        sw = c.get("/sw.js").text
        for path in re.search(r"SHELL = \[(.*?)\]", sw).group(1).replace('"', "").split(", "):
            assert c.get(path).status_code == 200, path
