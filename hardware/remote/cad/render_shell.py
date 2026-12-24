"""Renders of the production shell: exploded view, cross-section and assembled view.

    xvfb-run -a python3 render_shell.py      (after shell.py)
"""

from __future__ import annotations

import os

import pyvista as pv

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "out")

COL = {
    "front": "#8b8e93", "back": "#2a2a2d", "cap": "#111113", "pcb": "#1d5c3a",
    "switches": "#e8e4dc", "module": "#050505", "battery": "#b9a46a",
}


def load():
    parts = {}
    for f in sorted(os.listdir(OUT)):
        if not f.endswith(".stl") or f == "caps_all.stl" or f.startswith(("concept_", "dock_", "standin_dock_")):
            continue
        name = f[:-4].replace("standin_", "")
        parts[name] = pv.read(os.path.join(OUT, f))
    return parts


def colour(name):
    return COL["cap"] if name.startswith("cap_") else COL[name]


def scene(window=(1100, 1500)):
    pl = pv.Plotter(off_screen=True, window_size=window)
    pl.set_background("#f2f2f2", top="#ffffff")
    pl.enable_anti_aliasing("ssaa")
    for pos, k in (((140, 160, 260), 0.9), ((-200, -100, 120), 0.45), ((0, -60, -250), 0.4)):
        pl.add_light(pv.Light(position=pos, focal_point=(0, 0, 0), intensity=k))
    return pl


def shot(pl, name, pos, focal=(0, 0, 10), zoom=1.0, up=(0, 1, 0)):
    pl.camera_position = [pos, focal, up]
    pl.camera.view_angle = 24
    pl.reset_camera()
    pl.camera.zoom(zoom)
    pl.reset_camera_clipping_range()
    out = os.path.join(OUT, f"shell_{name}.png")
    pl.screenshot(out)
    pl.close()
    print(out)


def exploded(parts):
    lift = {"back": -36, "battery": -24, "pcb": 0, "switches": 0, "module": 18, "front": 40}
    pl = scene((1300, 1500))
    for n, m in parts.items():
        dz = 58 if n.startswith("cap_") else lift.get(n, 0)
        pl.add_mesh(m.translate((0, 0, dz), inplace=False), color=colour(n), pbr=True, roughness=0.6,
                    metallic=0.0, smooth_shading=True, split_sharp_edges=True)
    shot(pl, "exploded", (260, -230, 190), focal=(0, 0, 12), zoom=1.15, up=(0, 0, 1))


def section(parts):
    """Cut along x = 0 (through HOME, the D-pad, MUTE and C1) and look from the side."""
    pl = scene((1600, 700))
    for n, m in parts.items():
        try:
            c = m.clip(normal=(1, 0, 0), origin=(0.01, 0, 0), invert=True)
        except Exception:
            continue
        if c.n_points:
            pl.add_mesh(c, color=colour(n), pbr=True, roughness=0.6, metallic=0.0, smooth_shading=False)
    shot(pl, "section", (300, 0, 10), focal=(0, 0, 10), zoom=2.0, up=(0, 0, 1))


def detail(parts):
    """Close-up section through the D-pad: caps, flanges, pushers, plunger stand-ins."""
    pl = scene((1400, 800))
    for n, m in parts.items():
        c = m.clip(normal=(1, 0, 0), origin=(0.01, 0, 0), invert=True)
        if c.n_points:
            pl.add_mesh(c, color=colour(n), pbr=True, roughness=0.6, metallic=0.0, smooth_shading=False)
    pl.camera_position = [(140, -27, 14), (0, -27, 14), (0, 0, 1)]
    pl.camera.view_angle = 24
    pl.camera.zoom(3.2)
    pl.reset_camera_clipping_range()
    out = os.path.join(OUT, "shell_section_dpad.png")
    pl.screenshot(out)
    pl.close()
    print(out)


def assembled(parts):
    pl = scene()
    for n, m in parts.items():
        if n in ("pcb", "switches", "battery"):
            continue
        pl.add_mesh(m, color=colour(n), pbr=True, roughness=0.75 if n == "front" else 0.3, metallic=0.0,
                    smooth_shading=True, split_sharp_edges=True)
    shot(pl, "assembled", (150, -170, 250), zoom=1.05)
    pl = scene()
    for n, m in parts.items():
        if n in ("front",) or n.startswith("cap_"):
            continue
        pl.add_mesh(m, color=colour(n), pbr=True, roughness=0.6, metallic=0.0, smooth_shading=True,
                    split_sharp_edges=True)
    shot(pl, "back_open", (-120, -160, 260), focal=(0, 0, 4), zoom=1.05)


if __name__ == "__main__":
    p = load()
    exploded(p)
    section(p)
    detail(p)
    assembled(p)
