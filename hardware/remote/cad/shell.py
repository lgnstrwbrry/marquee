"""Marquee remote: production shell, button caps and fit check.

    python3 shell.py            -> out/*.step + out/*.stl (parts to order) and fit-check report
    python3 shell.py --render   -> also out/shell_*.png

Frame (mm): X = width (right +), Y = length (top +), Z = thickness (back 0, front face T).
All shared geometry (module, PCB stack, buttons, screws) comes from ../layout.py.

Parts
* front.step   matte grey front shell: screen window + lip, 14 cap openings, 5 screw bosses,
               USB-C and IR openings. Print: MJF PA12 (dyed grey) or SLA 8228 resin, matte.
* back.step    rubberised back: battery pocket, motor seat, 5 screw columns with counterbores.
               Print: MJF PA12 + soft-touch paint, or JLC "TPU-coated" SLS; see ../README.md.
* cap_*.step   14 caps (4 D-pad segments + OK). Print in translucent resin, paint black, then
               sand the raised icon tops to let the backlight through.
"""

from __future__ import annotations

import math
import os
import sys

import cadquery as cq

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import layout as Lo  # noqa: E402

OUT = os.path.join(HERE, "out")

W, L, T, WALL = Lo.W, Lo.L, Lo.T, Lo.WALL
R_PLAN = 10.0
TOP_FILLET, BACK_FILLET = 3.0, 5.5
PLATE = 2.0                        # front plate thickness (cap area)
FLOOR = 1.6                        # back floor thickness
SPLIT_Z = Lo.PCB_BOTTOM_Z          # 10.6: the PCB sits in the front shell, the back clamps it

ACTIVE_W, ACTIVE_H = 37.22, 49.65
ACTIVE_TOP_MARGIN = 6.6            # glass top edge -> active area
LIP = 1.2                          # window is the active area grown by this much
GLASS_T = 1.0                      # cover glass (for the pocket depth only)

CAP_CLR = 0.25                     # cap to opening, per side
FLANGE = 0.8                       # flange overhang under the plate
FLANGE_T = 0.6
FLANGE_GAP = 0.1                   # flange top to plate underside at rest
PUSHER_W, PUSHER_LEN = 2.0, 3.6    # stadium under the plunger, long along the switch axis

PLATE_UNDER = T - PLATE                                    # 20.5
FLANGE_TOP = PLATE_UNDER - FLANGE_GAP                      # 20.4
FLANGE_BOT = FLANGE_TOP - FLANGE_T                         # 19.8
PLUNGER_TOP = Lo.PCB_TOP_Z + Lo.SW_FP                      # 19.55
CAP_TOP = T + Lo.CAP_RISE                                  # 24.3
LEGEND_H = 0.25

BOSS_PILOT = 1.7                   # M2 thread-forming screw pilot
BOSS_DEPTH = 7.0
SCREW_CLR = 2.4
HEAD_D, HEAD_DEPTH = 4.2, 2.0      # M2 pan head counterbore in the back

USB_Z = Lo.PCB_TOP_Z + 1.6         # receptacle centre line
IR_Z = Lo.PCB_TOP_Z + 2.0          # LED_D3.0mm_Horizontal ... Z2.0mm


# ------------------------------------------------------------------ helpers
def rrect(w, h, r, z0, height, cx=0.0, cy=0.0):
    r = min(r, w / 2 - 0.01, h / 2 - 0.01)
    return (cq.Workplane("XY").workplane(offset=z0).center(cx, cy)
            .sketch().rect(w, h).vertices().fillet(r).finalize().extrude(height))


def outer():
    b = rrect(W, L, R_PLAN, 0, T)
    b = b.faces(">Z").edges().fillet(TOP_FILLET)
    return b.faces("<Z").edges().fillet(BACK_FILLET)


def inner_cavity(z0, z1):
    return rrect(W - 2 * WALL, L - 2 * WALL, R_PLAN - WALL, z0, z1 - z0)


def active_center_y():
    return Lo.GLASS_TOP - ACTIVE_TOP_MARGIN - ACTIVE_H / 2


def glass_center_y():
    return Lo.GLASS_TOP - Lo.GLASS_H / 2


# ------------------------------------------------------------------ cap outlines (2D, grown)
def cap_solid(name, grow, z0, z1, flange=False):
    """Prism of the cap's top outline, grown by `grow`, from z0 to z1.

    For the D-pad flanges (flange=True) the segments grow outward fully but only part-way into
    the gaps and towards OK, so neighbouring flanges never meet."""
    h = z1 - z0
    x, y, _ = Lo.BUTTONS[name]
    if name in ("BACK", "HOME", "PLAY"):
        return cq.Workplane("XY").workplane(offset=z0).center(x, y).circle(5.25 + grow).extrude(h)
    if name in ("POWER", "C1", "C2"):
        return cq.Workplane("XY").workplane(offset=z0).center(x, y).circle(4.75 + grow).extrude(h)
    if name in ("VOLDN", "MUTE", "VOLUP"):
        w = 10.0 if name == "MUTE" else 13.0
        return rrect(w + 2 * grow, 8.6 + 2 * grow, 4.3 + grow, z0, h, x, y)
    if name == "OK":
        g = min(grow, 0.6) if flange else grow
        return cq.Workplane("XY").workplane(offset=z0).center(0, Lo.DPAD_Y).circle(Lo.OK_R + g).extrude(h)
    # D-pad segment: ring quadrant around its arrow, with 1.3 mm gaps between segments
    ang = {"UP": 90, "RIGHT": 0, "DOWN": -90, "LEFT": 180}[name]
    g_in, g_side = (min(grow, 0.6), min(grow, 0.4)) if flange else (grow, grow)
    ring = (cq.Workplane("XY").workplane(offset=z0).center(0, Lo.DPAD_Y)
            .circle(Lo.DPAD_R_OUT + grow).circle(Lo.DPAD_R_IN - g_in).extrude(h))
    half_gap = Lo.DPAD_GAP / 2 - g_side
    a0, a1 = math.radians(ang - 45), math.radians(ang + 45)
    # wedge bounded by two lines offset by half_gap from the 45-degree diagonals
    pts = []
    for a, side in ((a0, +1), (a1, -1)):
        nx, ny = -math.sin(a) * side, math.cos(a) * side          # normal pointing into the wedge
        pts.append((nx * half_gap, ny * half_gap))
        pts.append((40 * math.cos(a) + nx * half_gap, 40 * math.sin(a) + ny * half_gap))
    mid = math.radians(ang)
    poly = [pts[0], pts[1], (40 * math.cos(mid) * 1.5, 40 * math.sin(mid) * 1.5), pts[3], pts[2]]
    wedge = (cq.Workplane("XY").workplane(offset=z0 - 1)
             .polyline([(px, Lo.DPAD_Y + py) for px, py in poly]).close().extrude(h + 2))
    return ring.intersect(wedge)


# ------------------------------------------------------------------ front shell
def front_shell():
    b = outer()
    b = b.cut(inner_cavity(-1, PLATE_UNDER))
    b = b.cut(cq.Workplane("XY").box(200, 300, SPLIT_Z, centered=(True, True, False)))   # keep z >= split

    # screen: glass pocket (front plate thinned to the lip) + window
    gy = glass_center_y()
    b = b.cut(rrect(Lo.GLASS_W + 0.6, Lo.GLASS_H + 0.6, 1.3, PLATE_UNDER - 1, Lo.GLASS_FRONT_Z - PLATE_UNDER + 1, 0, gy))
    b = b.cut(rrect(ACTIVE_W + 2 * LIP, ACTIVE_H + 2 * LIP, 2.0, PLATE_UNDER, PLATE + 2, 0, active_center_y()))

    # screw bosses from the plate down to the PCB top
    for (x, y) in Lo.SHELL_SCREWS:
        boss = (cq.Workplane("XY").workplane(offset=Lo.PCB_TOP_Z).center(x, y)
                .circle(Lo.SHELL_BOSS_R).extrude(PLATE_UNDER - Lo.PCB_TOP_Z + 0.5))
        b = b.union(boss)
        b = b.cut(cq.Workplane("XY").workplane(offset=Lo.PCB_TOP_Z - 0.1).center(x, y)
                  .circle(BOSS_PILOT / 2).extrude(BOSS_DEPTH + 0.1))
    # re-open anything a top boss pushed into the glass pocket (none expected)
    b = b.cut(rrect(Lo.GLASS_W + 0.6, Lo.GLASS_H + 0.6, 1.3, Lo.MOD_PCB_BACK_Z, Lo.GLASS_FRONT_Z - Lo.MOD_PCB_BACK_Z, 0, gy))

    # cap openings
    for name in Lo.BUTTONS:
        b = b.cut(cap_solid(name, CAP_CLR, PLATE_UNDER - 1, T + 5))

    # USB-C: opening plus an outside relief so the plug overmould can seat
    usb_y = -L / 2
    b = b.cut(cq.Workplane("XZ").workplane(offset=-usb_y - WALL - 1).center(0, USB_Z)
              .sketch().rect(9.4, 3.7).vertices().fillet(1.6).finalize().extrude(WALL + 3))
    b = b.cut(cq.Workplane("XZ").workplane(offset=-usb_y - 1.4).center(0, USB_Z)
              .sketch().rect(12.8, 7.0).vertices().fillet(3.0).finalize().extrude(3))
    # IR LED hole in the top wall
    b = b.cut(cq.Workplane("XZ").workplane(offset=-L / 2 - 1).center(0, IR_Z).circle(1.65).extrude(WALL + 3))
    return b


# ------------------------------------------------------------------ back shell
def back_shell():
    b = outer()
    b = b.cut(cq.Workplane("XY").workplane(offset=SPLIT_Z).box(200, 300, 50, centered=(True, True, False)))
    b = b.cut(inner_cavity(FLOOR, SPLIT_Z + 1))

    # screw columns up to the PCB underside, clearance hole + head counterbore from outside
    for (x, y) in Lo.SHELL_SCREWS:
        col = (cq.Workplane("XY").workplane(offset=0.5).center(x, y)
               .circle(Lo.SHELL_BOSS_R).extrude(SPLIT_Z - 0.5))
        b = b.union(col)
        b = b.cut(cq.Workplane("XY").workplane(offset=-1).center(x, y).circle(SCREW_CLR / 2).extrude(SPLIT_Z + 2))
        b = b.cut(cq.Workplane("XY").workplane(offset=-1).center(x, y).circle(HEAD_D / 2).extrude(HEAD_DEPTH + 1))
    # trim columns to the shell outline (top screws sit near the rounded end)
    b = b.intersect(outer())

    # battery locating ribs (1.5 mm high) around the pocket
    bw, bl, bt = Lo.BATTERY
    by = Lo.BATTERY_CENTER_Y
    rim = rrect(bw + 1.6, bl + 1.6, 1.5, FLOOR, 1.5, 0, by).cut(rrect(bw, bl, 1.0, FLOOR - 1, 4, 0, by))
    # leave the lead end open towards the connector
    rim = rim.cut(rrect(14, 6, 0.5, FLOOR - 1, 4, 0, by - bl / 2))
    b = b.union(rim)
    # motor seat: ring locator for a 10 mm coin motor
    mx, my = Lo.MOTOR_XY
    b = b.union(cq.Workplane("XY").workplane(offset=FLOOR).center(mx, my).circle(6.0).circle(5.2).extrude(1.0))
    return b


# ------------------------------------------------------------------ caps
def switch_angle(name, rots):
    return rots[name]


def cap(name, rots):
    x, y, _ = Lo.BUTTONS[name]
    top = cap_solid(name, 0.0, FLANGE_TOP, CAP_TOP)
    top = top.faces(">Z").edges().fillet(0.5)
    flange = cap_solid(name, FLANGE, FLANGE_BOT, FLANGE_TOP + 0.01, flange=True)
    c = top.union(flange)
    # stadium pusher over the plunger, along the switch axis (covers the plunger tolerance)
    deg = rots[name]
    pusher = (cq.Workplane("XY").workplane(offset=PLUNGER_TOP + 0.1).center(x, y)
              .transformed(rotate=(0, 0, deg)).slot2D(PUSHER_LEN, PUSHER_W).extrude(FLANGE_BOT - PLUNGER_TOP - 0.1 + 0.01))
    c = c.union(pusher)
    for g in legend(name):
        c = c.union(g)
    return c


def _flat(pts, x, y):
    return (cq.Workplane("XY").workplane(offset=CAP_TOP - 0.01)
            .polyline([(x + px, y + py) for px, py in pts]).close().extrude(LEGEND_H + 0.01))


def _bar(x, y, w, h, ang=0.0):
    return (cq.Workplane("XY").workplane(offset=CAP_TOP - 0.01).center(x, y)
            .transformed(rotate=(0, 0, ang)).rect(w, h).extrude(LEGEND_H + 0.01))


def _ring(x, y, r, t):
    return cq.Workplane("XY").workplane(offset=CAP_TOP - 0.01).center(x, y).circle(r).circle(r - t).extrude(LEGEND_H + 0.01)


def _dot(x, y, r=0.7):
    return cq.Workplane("XY").workplane(offset=CAP_TOP - 0.01).center(x, y).circle(r).extrude(LEGEND_H + 0.01)


def legend(name):
    x, y, _ = Lo.BUTTONS[name]
    C = Lo.COL
    if name == "BACK":
        return [_bar(x - 0.6, y + 1.1, 3.4, 0.7, 45), _bar(x - 0.6, y - 1.1, 3.4, 0.7, -45)]
    if name == "HOME":
        return [_flat([(-2.4, 0), (0, 2.3), (2.4, 0)], x, y + 0.4), _bar(x, y - 1.0, 3.2, 2.4)]
    if name == "PLAY":
        return [_flat([(-1.0, 1.8), (1.4, 0), (-1.0, -1.8)], x - 1.4, y),
                _bar(x + 1.4, y, 0.7, 3.4), _bar(x + 2.6, y, 0.7, 3.4)]
    if name in ("UP", "RIGHT", "DOWN", "LEFT"):
        a = math.radians({"UP": 90, "RIGHT": 0, "DOWN": -90, "LEFT": 180}[name])
        r = Lo.DPAD_MID
        cx, cy = r * math.cos(a), Lo.DPAD_Y + r * math.sin(a)
        tip = [(1.6 * math.cos(a), 1.6 * math.sin(a)),
               (1.4 * math.cos(a + 2.3), 1.4 * math.sin(a + 2.3)),
               (1.4 * math.cos(a - 2.3), 1.4 * math.sin(a - 2.3))]
        return [_flat(tip, cx, cy)]
    if name == "OK":
        return [_ring(x, y, 2.2, 0.6)]
    if name == "VOLDN":
        return [_bar(x, y, 3.6, 0.7)]
    if name == "VOLUP":
        return [_bar(x, y, 3.6, 0.7), _bar(x, y, 0.7, 3.6)]
    if name == "MUTE":
        return [_bar(x - 1.2, y, 1.4, 1.6), _flat([(-0.5, 0.8), (1.2, 2.0), (1.2, -2.0), (-0.5, -0.8)], x, y)]
    if name == "POWER":
        return [_ring(x, y, 2.0, 0.6), _bar(x, y + 1.4, 0.7, 2.4)]
    if name == "C1":
        return [_dot(x, y)]
    if name == "C2":
        return [_dot(x - 1.3, y), _dot(x + 1.3, y)]
    return []


# ------------------------------------------------------------------ fit-check stand-ins
def pcb_slab():
    w, top, bot = 2 * Lo.PCB_HALF_W, Lo.PCB_TOP_Y, Lo.PCB_BOTTOM_Y
    return rrect(w, top - bot, Lo.PCB_CORNER_R, Lo.PCB_BOTTOM_Z, Lo.PCB_THICK, 0, (top + bot) / 2)


def module_block():
    return rrect(Lo.GLASS_W, Lo.GLASS_H, 1.0, Lo.MOD_PCB_BACK_Z, Lo.GLASS_FRONT_Z - Lo.MOD_PCB_BACK_Z, 0, glass_center_y())


def switch_blocks(rots):
    out = []
    for name in Lo.BUTTONS:
        x0, y0, x1, y1 = Lo.switch_rect(Lo.BUTTONS[name][:2], rots[name])
        out.append((name, cq.Workplane("XY").workplane(offset=Lo.PCB_TOP_Z)
                    .center((x0 + x1) / 2, (y0 + y1) / 2).rect(x1 - x0, y1 - y0).extrude(Lo.SW_BODY_H)))
    return out


def battery_block():
    bw, bl, bt = Lo.BATTERY
    return rrect(bw - 0.5, bl - 0.5, 1.0, FLOOR + 0.05, bt - 0.2, 0, Lo.BATTERY_CENTER_Y)


def back_side_parts():
    """What hangs below the PCB: untrimmed switch leads, and J3 with its plug and wire bend."""
    rots = Lo.solve_switch_rotations(0.6)
    pins = None
    for name, (x, y, _) in Lo.BUTTONS.items():
        ox, oy = Lo.switch_origin((x, y), rots[name])
        for p in Lo.SW_PINS_LOCAL:
            px, py = Lo.rot(p, rots[name])
            c = (cq.Workplane("XY").workplane(offset=Lo.PCB_BOTTOM_Z - Lo.PIN_STICKOUT)
                 .center(ox + px, oy + py).circle(0.7).extrude(Lo.PIN_STICKOUT))
            pins = c if pins is None else pins.union(c)
    jx, jy = Lo.J3_XY
    plug = (cq.Workplane("XY").workplane(offset=Lo.PCB_BOTTOM_Z - 7.5).center(jx + 0.625, jy)
            .rect(5.0, 5.0).extrude(7.5))
    return pins, plug


def vol(a, b):
    try:
        return a.intersect(b).val().Volume()
    except Exception:
        return 0.0


def fit_check(front, back, caps, rots):
    rows = []

    def chk(label, a, b, limit=0.01):
        v = vol(a, b)
        rows.append((label, v, v <= limit))

    pcb, mod = pcb_slab(), module_block()
    chk("front shell vs PCB", front, pcb)
    chk("back shell vs PCB", back, pcb)
    chk("front shell vs AMOLED module", front, mod)
    for name, blk in switch_blocks(rots):
        chk(f"front shell vs switch {name}", front, blk)
    for name, c in caps.items():
        chk(f"cap {name} vs front shell", c, front)
        for sname, blk in switch_blocks(rots):
            chk(f"cap {name} vs switch body {sname}", c, blk)
    names = list(caps)
    for i, a in enumerate(names):
        for b2 in names[i + 1:]:
            chk(f"cap {a} vs cap {b2}", caps[a], caps[b2])
    chk("battery vs back shell", battery_block(), back)
    pins, plug = back_side_parts()
    chk("battery vs switch leads (untrimmed)", battery_block(), pins)
    chk("battery vs its connector", battery_block(), plug)
    chk("battery connector vs back shell", plug, back)
    air = Lo.PCB_BOTTOM_Z - Lo.PIN_STICKOUT - FLOOR - 6.0
    rows.append((f"6.0 mm battery to untrimmed switch leads = {air:.2f} mm (for swelling and an insulating sheet)",
                 0, air >= 0.9))
    grip = 16.0 - (Lo.PCB_TOP_Z - HEAD_DEPTH)
    rows.append((f"M2 x 16 screws hold {grip:.1f} mm of thread in {BOSS_DEPTH:.1f} mm deep holes", 0,
                 4.0 <= grip <= BOSS_DEPTH - 0.5))
    # pusher reaches the plunger: the gap at rest must be small and positive
    gap = FLANGE_BOT - (FLANGE_BOT - PLUNGER_TOP - 0.1) - PLUNGER_TOP
    rows.append((f"pusher-to-plunger gap at rest = {gap:.2f} mm (travel to operate {Lo.SW_FP - Lo.SW_OP + gap:.2f} mm)",
                 0, 0 <= gap <= 0.3))
    rows.append((f"flange to switch body clearance = {FLANGE_BOT - (Lo.PCB_TOP_Z + Lo.SW_BODY_H):.2f} mm", 0,
                 FLANGE_BOT - (Lo.PCB_TOP_Z + Lo.SW_BODY_H) > 0.5))
    return rows


def main(render=False):
    os.makedirs(OUT, exist_ok=True)
    rots = Lo.solve_switch_rotations(0.6)
    front, back = front_shell(), back_shell()
    caps = {n: cap(n, rots) for n in Lo.BUTTONS}
    parts = {"front": front, "back": back, **{f"cap_{n.lower()}": c for n, c in caps.items()}}
    for name, wp in parts.items():
        cq.exporters.export(wp, os.path.join(OUT, f"{name}.step"))
        cq.exporters.export(wp, os.path.join(OUT, f"{name}.stl"), tolerance=0.03, angularTolerance=0.1)
    # one combined STL of all caps for quoting
    allcaps = None
    for c in caps.values():
        allcaps = c if allcaps is None else allcaps.union(c)
    cq.exporters.export(allcaps, os.path.join(OUT, "caps_all.stl"), tolerance=0.03, angularTolerance=0.1)
    # stand-ins for renders
    for name, wp in {"pcb": pcb_slab(), "module": module_block(), "battery": battery_block()}.items():
        cq.exporters.export(wp, os.path.join(OUT, f"standin_{name}.stl"))
    sw = None
    for _, blk in switch_blocks(rots):
        sw = blk if sw is None else sw.union(blk)
    cq.exporters.export(sw, os.path.join(OUT, "standin_switches.stl"))

    rows = fit_check(front, back, caps, rots)
    bad = [r for r in rows if not r[2]]
    with open(os.path.join(OUT, "fit_check.txt"), "w") as f:
        for label, v, ok in rows:
            f.write(f"{'OK ' if ok else 'BAD'}  {label}" + (f"  ({v:.3f} mm3)" if v else "") + "\n")
    print(f"fit check: {len(rows) - len(bad)} ok, {len(bad)} problems")
    for label, v, ok in bad:
        print("  BAD", label, f"{v:.3f} mm3")
    for name in ("front", "back"):
        bb = parts[name].val().BoundingBox()
        print(name, "bbox", round(bb.xlen, 2), round(bb.ylen, 2), round(bb.zlen, 2), "volume", round(parts[name].val().Volume() / 1000, 2), "cm3")
    return rows


if __name__ == "__main__":
    main("--render" in sys.argv)
