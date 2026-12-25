"""The web app's files agree with each other and with the server."""

import re
from pathlib import Path

from marquee.config import THEMES

WEB = Path(__file__).parent.parent / "marquee" / "web"


def palettes() -> dict[str, dict[str, str]]:
    js = (WEB / "theme.js").read_text(encoding="utf-8")
    block = js[js.index("const THEMES = {"):js.index("const get =")]
    return {m[1]: dict(re.findall(r'(\w+): "(#[0-9a-f]{6})"', m[2]))
            for m in re.finditer(r"^\s+(\w+):\s+\{(.+)\},$", block, re.M)}


def contrast(a: str, b: str) -> float:
    def lum(h: str) -> float:
        c = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, bl = (v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in c)
        return 0.2126 * r + 0.7152 * g + 0.0722 * bl
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def test_server_and_app_offer_the_same_themes():
    assert sorted(palettes()) == sorted(THEMES)


def test_every_theme_is_readable():
    for name, t in palettes().items():
        pairs = [("text", "bg"), ("text", "raised"), ("muted", "bg"), ("muted", "raised"),
                 ("accent", "bg"), ("accent", "raised"), ("ink", "sign")]
        for fg, bg in pairs:
            assert contrast(t[fg], t[bg]) >= 4.5, f"{name}: {fg} on {bg}"


def test_offline_copy_lists_real_files():
    sw = (WEB / "sw.js").read_text(encoding="utf-8")
    shell = re.search(r"const SHELL = \[(.*?)\]", sw, re.S)[1]
    for f in re.findall(r'"/([^"]+)"', shell):
        assert (WEB / f).is_file(), f
