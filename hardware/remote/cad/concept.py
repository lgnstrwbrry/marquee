"""Marquee remote: concept model for layout/look approval.

Coordinates: X = width (left -, right +), Y = length (top of remote +), Z = thickness
(back = 0, front face = T). Dimensions in mm. The AMOLED module outline is an
estimate until the Waveshare drawing is confirmed.
"""

from __future__ import annotations

import math
import os
import sys

import cadquery as cq

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "out")

# ---------------------------------------------------------------- parameters
W, L, T = 52.0, 156.0, 20.0          # body
R_PLAN = 10.0                        # plan-view corner radius
SPLIT_Z = 8.5                        # front shell / rubber back split height
GLASS_W, GLASS_H = 44.72, 61.56     # AMOLED module glass (Waveshare drawing)
GLASS_TOP = L / 2 - 8.0              # top edge of the glass (room for the IR LED above)
ACTIVE_W, ACTIVE_H = 37.22, 49.65    # active area (drawing)
ACTIVE_TOP_MARGIN = 6.6              # glass top edge -> active area (measured off the drawing, ~)
LIP = 1.2                            # front lip overlaps the glass's black border by this much
LIP_T = 0.8                          # lip thickness: glass sits this far below the front face
CAP_H = 1.8                          # cap rise above the front face

ROW1_Y = -1.5                        # Back | Home | Play
DPAD_Y = -27.0
DPAD_R_OUT, DPAD_R_IN, OK_R = 17.0, 7.6, 6.4
ROW3_Y = -52.0                       # Vol- | Mute | Vol+
ROW4_Y = -64.5                       # Power | 1 | 2
COL = 15.0


def body() -> cq.Workplane:
    b = (cq.Workplane("XY").sketch().rect(W, L).vertices().fillet(R_PLAN).finalize()
         .extrude(T))
    b = b.faces(">Z").edges().fillet(3.0)
    b = b.faces("<Z").edges().fillet(5.5)
    # window over the active area (lip covers the glass's black border)
    ay = active_center_y()
    b = b.cut(cq.Workplane("XY").workplane(offset=T - 3).center(0, ay)
              .sketch().rect(ACTIVE_W + 2 * LIP, ACTIVE_H + 2 * LIP).vertices().fillet(2.0).finalize().extrude(6))
    # button openings (clearance 0.4 around each cap)
    for wp in cap_footprints(0.4):
        b = b.cut(wp)
    # USB-C opening (bottom end) and IR window (top end)
    b = b.cut(cq.Workplane("XZ").workplane(offset=L / 2).center(0, 7.0)
              .sketch().rect(9.2, 3.4).vertices().fillet(1.5).finalize().extrude(-6))
    return b


def ir_window() -> cq.Workplane:
    return (cq.Workplane("XZ").workplane(offset=-L / 2 - 0.2).center(0, 11.5)
            .sketch().rect(14, 4.6).vertices().fillet(2.2).finalize().extrude(1.4))


def split(b: cq.Workplane):
    big = 400
    front = b.intersect(cq.Workplane("XY").workplane(offset=SPLIT_Z).box(big, big, big, centered=(True, True, False)))
    back = b.intersect(cq.Workplane("XY").workplane(offset=SPLIT_Z - big).box(big, big, big, centered=(True, True, False)))
    return front, back


def active_center_y() -> float:
    return GLASS_TOP - ACTIVE_TOP_MARGIN - ACTIVE_H / 2


def glass() -> cq.Workplane:
    gy = GLASS_TOP - GLASS_H / 2
    return (cq.Workplane("XY").workplane(offset=T - LIP_T - 1.0).center(0, gy)
            .sketch().rect(GLASS_W, GLASS_H).vertices().fillet(1.0).finalize().extrude(1.0))


def round_cap(x, y, d, grow=0.0):
    return (cq.Workplane("XY").workplane(offset=T - 2.5).center(x, y)
            .circle(d / 2 + grow).extrude(2.5 + CAP_H))


def pill_cap(x, y, w, h, grow=0.0):
    return (cq.Workplane("XY").workplane(offset=T - 2.5).center(x, y)
            .sketch().rect(w + 2 * grow, h + 2 * grow).vertices().fillet(min(w, h) / 2 + grow - 0.01)
            .finalize().extrude(2.5 + CAP_H))


def dpad_ring(grow=0.0):
    ring = (cq.Workplane("XY").workplane(offset=T - 2.5).center(0, DPAD_Y)
            .circle(DPAD_R_OUT + grow).circle(DPAD_R_IN - grow).extrude(2.5 + CAP_H - 0.2))
    if grow:
        return [ring]
    segs = []
    gap = 1.3
    for k in range(4):
        a = math.radians(45 + 90 * k)
        wedge = (cq.Workplane("XY").workplane(offset=T - 3)
                 .polyline([(0, DPAD_Y), (40 * math.cos(a), DPAD_Y + 40 * math.sin(a)),
                            (40 * math.cos(a + math.pi / 2), DPAD_Y + 40 * math.sin(a + math.pi / 2))]).close()
                 .extrude(10))
        seg = ring.intersect(wedge)
        # open a gap between segments
        for edge_a in (a, a + math.pi / 2):
            slot = (cq.Workplane("XY").workplane(offset=T - 3).center(0, DPAD_Y)
                    .transformed(rotate=(0, 0, math.degrees(edge_a)))
                    .center(20, 0).rect(40, gap).extrude(10))
            seg = seg.cut(slot)
        segs.append(seg)
    return segs


def cap_footprints(grow):
    fp = []
    for x in (-COL, 0, COL):
        fp.append(round_cap(x, ROW1_Y, 10.5, grow))
        fp.append(round_cap(x, ROW4_Y, 9.5, grow))
    fp += [pill_cap(-COL, ROW3_Y, 13, 8.6, grow), pill_cap(0, ROW3_Y, 10, 8.6, grow), pill_cap(COL, ROW3_Y, 13, 8.6, grow)]
    fp += dpad_ring(grow)
    fp.append(round_cap(0, DPAD_Y, 2 * OK_R, grow))
    return fp


def caps():
    out = []
    for x in (-COL, 0, COL):
        out.append(round_cap(x, ROW1_Y, 10.5))
        out.append(round_cap(x, ROW4_Y, 9.5))
    out += [pill_cap(-COL, ROW3_Y, 13, 8.6), pill_cap(0, ROW3_Y, 10, 8.6), pill_cap(COL, ROW3_Y, 13, 8.6)]
    out += dpad_ring()
    out.append(round_cap(0, DPAD_Y, 2 * OK_R))
    # soften the tops
    return [c.faces(">Z").edges().fillet(0.6) for c in out]


# ------------------------------------------------------------- legends (backlit icons)
LZ = T + CAP_H + 0.02


def _flat(pts, x, y, s=1.0):
    return (cq.Workplane("XY").workplane(offset=LZ)
            .polyline([(x + px * s, y + py * s) for px, py in pts]).close().extrude(0.08))


def _bar(x, y, w, h, ang=0.0):
    return (cq.Workplane("XY").workplane(offset=LZ).center(x, y)
            .transformed(rotate=(0, 0, ang)).rect(w, h).extrude(0.08))


def _ring(x, y, r, t):
    return cq.Workplane("XY").workplane(offset=LZ).center(x, y).circle(r).circle(r - t).extrude(0.08)


def legends():
    g = []
    # Back: chevron
    g += [_bar(-COL - 0.6, ROW1_Y + 1.1, 3.4, 0.7, 45), _bar(-COL - 0.6, ROW1_Y - 1.1, 3.4, 0.7, -45)]
    # Home: house
    g += [_flat([(-2.4, 0), (0, 2.3), (2.4, 0)], 0, ROW1_Y + 0.4),
          _bar(0, ROW1_Y - 1.0, 3.2, 2.4)]
    # Play/pause
    g += [_flat([(-1.0, 1.8), (1.4, 0), (-1.0, -1.8)], COL - 1.4, ROW1_Y),
          _bar(COL + 1.4, ROW1_Y, 0.7, 3.4), _bar(COL + 2.6, ROW1_Y, 0.7, 3.4)]
    # D-pad arrows
    r = (DPAD_R_OUT + DPAD_R_IN) / 2
    for k, ang in enumerate((90, 0, -90, 180)):
        a = math.radians(ang)
        cx, cy = r * math.cos(a), DPAD_Y + r * math.sin(a)
        tip = [(1.6 * math.cos(a), 1.6 * math.sin(a)),
               (1.4 * math.cos(a + 2.3), 1.4 * math.sin(a + 2.3)),
               (1.4 * math.cos(a - 2.3), 1.4 * math.sin(a - 2.3))]
        g.append(_flat(tip, cx, cy))
    # Vol- / Mute / Vol+
    g += [_bar(-COL, ROW3_Y, 3.6, 0.7), _bar(COL, ROW3_Y, 3.6, 0.7), _bar(COL, ROW3_Y, 0.7, 3.6)]
    g += [_bar(-1.2, ROW3_Y, 1.4, 1.6), _flat([(-0.5, 0.8), (1.2, 2.0), (1.2, -2.0), (-0.5, -0.8)], 0, ROW3_Y)]
    # Power
    g += [_ring(-COL, ROW4_Y, 2.0, 0.6), _bar(-COL, ROW4_Y + 1.4, 0.7, 2.4)]
    # Custom 1 / 2: dots
    g += [cq.Workplane("XY").workplane(offset=LZ).center(0, ROW4_Y).circle(0.7).extrude(0.08)]
    g += [cq.Workplane("XY").workplane(offset=LZ).center(COL - 1.3, ROW4_Y).circle(0.7).extrude(0.08),
          cq.Workplane("XY").workplane(offset=LZ).center(COL + 1.3, ROW4_Y).circle(0.7).extrude(0.08)]
    return g


# ------------------------------------------------------------- export + render
def export_all():
    os.makedirs(OUT, exist_ok=True)
    b = body()
    front, back = split(b)
    parts = {
        "front": front,
        "back": back,
        "glass": glass(),
        "ir": ir_window(),
    }
    for i, c in enumerate(caps()):
        parts[f"cap{i}"] = c
    for i, lg in enumerate(legends()):
        parts[f"legend{i}"] = lg
    paths = {}
    for name, wp in parts.items():
        p = os.path.join(OUT, f"concept_{name}.stl")
        cq.exporters.export(wp, p, tolerance=0.05, angularTolerance=0.15)
        paths[name] = p
    return paths


def render(paths, screen_png):
    import numpy as np
    import pyvista as pv

    colors = {
        "front": dict(color="#8b8e93", roughness=0.85, metallic=0.0),
        "back": dict(color="#2a2a2d", roughness=0.97, metallic=0.0),
        "glass": dict(color="#050505", roughness=0.08, metallic=0.2),
        "ir": dict(color="#3a1010", roughness=0.15, metallic=0.0, opacity=0.95),
        "cap": dict(color="#0d0d0e", roughness=0.18, metallic=0.05),
        "legend": dict(color="#f2efe8", roughness=0.6, metallic=0.0),
    }
    meshes = []
    for name, p in paths.items():
        key = next(k for k in colors if name.startswith(k))
        meshes.append((pv.read(p), colors[key]))

    # screen texture plane, sitting just above the glass
    plane = pv.Plane(center=(0, active_center_y(), T - LIP_T + 0.02), direction=(0, 0, 1),
                     i_size=ACTIVE_W, j_size=ACTIVE_H)
    tex = pv.read_texture(screen_png)

    views = {
        "front_34": dict(pos=(160, -150, 260), up=(0, 1, 0), zoom=1.05),
        "back_34": dict(pos=(-170, -110, -230), up=(0, 1, 0), zoom=1.05),
        "side": dict(pos=(400, 0, 10), up=(0, 1, 0), zoom=1.1),
        "front": dict(pos=(0, 0, 330), up=(0, 1, 0), zoom=1.1),
    }
    outs = []
    for vname, v in views.items():
        pl = pv.Plotter(off_screen=True, window_size=(1000, 1500))
        pl.set_background("#efefef", top="#ffffff")
        for m, kw in meshes:
            pl.add_mesh(m, pbr=True, smooth_shading=True, split_sharp_edges=True, **kw)
        pl.add_mesh(plane, texture=tex, ambient=0.85, diffuse=0.2, specular=0.0)
        pl.enable_anti_aliasing("ssaa")
        light1 = pv.Light(position=(120, 160, 260), focal_point=(0, 0, 0), intensity=0.9)
        light2 = pv.Light(position=(-200, -100, 100), focal_point=(0, 0, 0), intensity=0.45)
        light3 = pv.Light(position=(0, -50, -250), focal_point=(0, 0, 0), intensity=0.35)
        for li in (light1, light2, light3):
            pl.add_light(li)
        pl.camera_position = [v["pos"], (0, 0, T / 2), v["up"]]
        pl.camera.view_angle = 24
        pl.reset_camera()
        pl.camera.zoom(v.get("zoom", 1.25))
        pl.reset_camera_clipping_range()
        out = os.path.join(OUT, f"concept_{vname}.png")
        pl.screenshot(out)
        pl.close()
        outs.append(out)
    return outs


if __name__ == "__main__":
    screen = os.path.join(OUT, "screen_mock.png")
    os.makedirs(OUT, exist_ok=True)
    sys.path.insert(0, HERE)
    import screen_mock
    screen_mock.main(screen)
    paths = export_all()
    for o in render(paths, screen):
        print(o)
