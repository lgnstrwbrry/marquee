#!/usr/bin/env python3
"""Write a Raspberry Pi Imager repository JSON for a Marquee release image.

Usage: make_imager_json.py <image.img.xz> <download-url> <version> <out.json>

Users add https://github.com/<owner>/<repo>/releases/latest/download/marquee-imager.json
as a custom repository in Raspberry Pi Imager (App Options > Content Repository),
so Imager's own Wi-Fi / hostname / SSH-key customisation works with this image.
"""

import datetime
import hashlib
import json
import lzma
import sys
from pathlib import Path


def main() -> None:
    img, url, version, out = sys.argv[1:5]
    p = Path(img)
    dl = hashlib.sha256()
    ex = hashlib.sha256()
    extract_size = 0
    with p.open("rb") as raw:
        for chunk in iter(lambda: raw.read(1 << 20), b""):
            dl.update(chunk)
    with lzma.open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            ex.update(chunk)
            extract_size += len(chunk)
    repo = {
        "imager": {
            "latest_version": "2.0.0",
            "url": "https://www.raspberrypi.com/software/",
            "devices": [
                {"name": "Raspberry Pi 5", "tags": ["pi5-64bit"], "default": True,
                 "icon": "https://downloads.raspberrypi.com/imager/icons/RPi_5.png", "matching_type": "exclusive"},
                {"name": "Raspberry Pi 4", "tags": ["pi4-64bit"], "default": False,
                 "icon": "https://downloads.raspberrypi.com/imager/icons/RPi_4.png", "matching_type": "inclusive"},
            ],
        },
        "os_list": [{
            "name": f"Marquee {version}",
            "description": "Home theater controller: boots straight into the Marquee web app (http://marquee.local).",
            "icon": "https://downloads.raspberrypi.com/imager/icons/RPi_5.png",
            "url": url,
            "extract_size": extract_size,
            "extract_sha256": ex.hexdigest(),
            "image_download_size": p.stat().st_size,
            "image_download_sha256": dl.hexdigest(),
            "release_date": datetime.date.today().isoformat(),
            "init_format": "cloudinit-rpi",
            "devices": ["pi5-64bit", "pi4-64bit"],
            "capabilities": [],
        }],
    }
    Path(out).write_text(json.dumps(repo, indent=2))
    print(f"wrote {out}: {extract_size} bytes extracted, sha256 {ex.hexdigest()[:12]}…")


if __name__ == "__main__":
    main()
