"""The web app's files agree with each other and with the server."""

import re
from pathlib import Path

from marquee.config import STYLES, THEMES

WEB = Path(__file__).parent.parent / "marquee" / "web"


def palettes(name: str = "THEMES") -> dict[str, dict[str, str]]:
    js = (WEB / "theme.js").read_text(encoding="utf-8")
    start = js.index(f"const {name} = {{")
    block = js[start:js.index("\n  };", start)]
    return {m[1]: dict(re.findall(r'(\w+): "(#[0-9a-f]{6})"', m[2]))
            for m in re.finditer(r'^\s+"?(\w+)"?:\s+\{(.+)\},$', block, re.M)}


def contrast(a: str, b: str) -> float:
    def lum(h: str) -> float:
        c = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, bl = (v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in c)
        return 0.2126 * r + 0.7152 * g + 0.0722 * bl
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def test_server_and_app_offer_the_same_themes():
    assert sorted(palettes()) == sorted(THEMES)


def test_every_style_has_its_files_and_they_ship():
    styles = palettes("STYLES")
    assert list(styles) == STYLES
    for name in STYLES:
        assert (WEB / "styles" / f"{name}.webp").is_file(), f"no picture of {name} for Settings"
        assert name == "marquee" or (WEB / "styles" / f"{name}.css").is_file(), name
    assert '"web/styles/*"' in (WEB.parent.parent / "pyproject.toml").read_text(encoding="utf-8")


def test_style_files_only_use_bundled_files():
    """No fonts or pictures from the internet: Marquee has to look right with no connection."""
    for css in (WEB / "styles").glob("*.css"):
        text = css.read_text(encoding="utf-8")
        assert text.count("{") == text.count("}"), css.name
        for url in re.findall(r"""url\(["']?([^"')]+)""", text):
            assert url.startswith(("data:", "%23")) or (css.parent / url).is_file(), f"{css.name}: {url}"


def test_every_theme_is_readable():
    looks = {**palettes(), **{k: v for k, v in palettes("STYLES").items() if k != "marquee"}}
    for name, t in looks.items():
        pairs = [("text", "bg"), ("text", "raised"), ("muted", "bg"), ("muted", "raised"),
                 ("accent", "bg"), ("accent", "raised"), ("ink", "sign")]
        for fg, bg in pairs:
            assert contrast(t[fg], t[bg]) >= 4.5, f"{name}: {fg} on {bg}"


def test_offline_copy_lists_real_files():
    sw = (WEB / "sw.js").read_text(encoding="utf-8")
    shell = re.search(r"const SHELL = \[(.*?)\]", sw, re.S)[1]
    for f in re.findall(r'"/([^"]+)"', shell):
        assert (WEB / f).is_file(), f
