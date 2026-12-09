"""Renders of the charging dock: docked, empty, back, section and exploded views.

    xvfb-run -a python3 render_dock.py      (after dock.py and shell.py)
"""

from __future__ import annotations

import os

import pyvista as pv

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "out")
L, LEAN, FLOOR_Z = 156.0, 15.0, 20.0

COL = {
    "dock_body": "#3b3b3f", "dock_plate": "#26262a", "dock_sled": "#d8d2c4",
    "plugboard": "#141414", "socketboard": "#141414",
    "remote_front": "#8b8e93", "remote_back": "#2a2a2d", "cap": "#111113",
}


def mesh(name):
    return pv.read(os.path.join(OUT, f"{name}.stl"))


def docked(m):
    """Shell-frame mesh (remote centred on y = 0) -> where it sits in the dock."""
    return m.translate((0, L / 2, 0), inplace=False).rotate_x(90 - LEAN, point=(0, 0, 0), inplace=False) \
        .translate((0, 0, FLOOR_Z), inplace=False)


def load(remote=True):
    parts = {"dock_body": mesh("dock_body"), "dock_plate": mesh("dock_plate"),
             "dock_sled": mesh("standin_dock_sled"), "plugboard": mesh("standin_dock_plugboard"),
             "socketboard": mesh("standin_dock_socketboard")}
    if remote:
        parts["remote_front"] = mesh("standin_dock_remote_front")
        parts["remote_back"] = mesh("standin_dock_remote_back")
        for f in sorted(os.listdir(OUT)):
            if f.startswith("cap_") and f.endswith(".stl"):
                parts[f[:-4]] = docked(pv.read(os.path.join(OUT, f)))
    return parts


def colour(n):
    return COL["cap"] if n.startswith("cap_") else COL[n]


def scene(window=(1200, 1400)):
    pl = pv.Plotter(off_screen=True, window_size=window)
    pl.set_background("#f2f2f2", top="#ffffff")
    pl.enable_anti_aliasing("ssaa")
    for pos, k in (((160, -200, 260), 0.9), ((-220, 120, 160), 0.45), ((0, -260, 40), 0.35)):
        pl.add_light(pv.Light(position=pos, focal_point=(0, 0, 40), intensity=k))
    return pl


def add(pl, parts, skip=(), clip=False, shift=None):
    for n, m in parts.items():
        if n in skip:
            continue
        if shift and n in shift:
            m = m.translate(shift[n], inplace=False)
        if clip:
            m = m.clip(normal=(1, 0, 0), origin=(0.01, 0, 0), invert=True)
            if not m.n_points:
                continue
        metal = 0.0
        pl.add_mesh(m, color=colour(n), pbr=True, roughness=0.55, metallic=metal,
                    smooth_shading=not clip, split_sharp_edges=True)


def shot(pl, name, pos, focal, zoom=1.0, up=(0, 0, 1), fit=True):
    pl.camera_position = [pos, focal, up]
    pl.camera.view_angle = 24
    if fit:
        pl.reset_camera()
    pl.camera.zoom(zoom)
    pl.reset_camera_clipping_range()
    out = os.path.join(OUT, f"dock_{name}.png")
    pl.screenshot(out)
    pl.close()
    print(out)


def main():
    p = load()
    pl = scene()
    add(pl, p, skip=("dock_sled", "plugboard", "socketboard"))
    shot(pl, "docked", (230, -330, 260), (0, 10, 70), zoom=1.1)

    pl = scene((1300, 1000))
    add(pl, p, skip=("remote_front", "remote_back") + tuple(n for n in p if n.startswith("cap_")))
    shot(pl, "empty", (150, -190, 210), (0, 0, 22), zoom=1.25)

    pl = scene((1300, 1000))
    add(pl, p, skip=("dock_sled", "plugboard"))
    shot(pl, "back", (-170, 260, 120), (0, 20, 40), zoom=1.15)

    pl = scene((1300, 1300))
    add(pl, p, clip=True)
    shot(pl, "section", (260, -2, 22), (0, -2, 22), zoom=1.0, fit=False)

    pe = load(remote=False)
    pl = scene((1300, 1300))
    add(pl, pe, shift={"dock_plate": (0, 0, -45), "dock_sled": (0, -4, -28), "plugboard": (0, -4, -28),
                       "socketboard": (0, 0, -22)})
    shot(pl, "exploded", (210, -260, 120), (0, 0, 0), zoom=1.15)


if __name__ == "__main__":
    main()
