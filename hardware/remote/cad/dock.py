"""Marquee remote: charging dock (USB-C plug, remote leans back 15 degrees) and its fit check.

    python3 dock.py            -> out/dock_*.step + .stl and out/dock_fit_check.txt
    python3 dock.py --render   -> also out/dock_*.png (needs xvfb-run for PyVista)

The remote drops onto a USB-C plug that sticks up through the cradle floor. Two off-the-shelf
boards do the electrical part, wired with two wires (VBUS, GND):

* Adafruit 5978 "USB Type C Plug Breakout" (13.97 x 12.70 mm): plug centred on the board's
  mid-plane, 11.25 mm out of the board edge. It screws to the printed sled with two M2 screws
  and its edge butts against the underside of the cradle floor (the lip), so the remote's
  weight and your push go floor -> remote face, never through the plug.
* Adafruit 4090 "USB C Breakout - Downstream" (20.32 x 13.97 mm): the dock's power input on
  the back. Its 5.1 kOhm pull-downs on CC1/CC2 make any USB-C charger turn on 5 V.
  Two M2 screws into bosses under the base top.

Frames (mm)
* Remote frame R (the shell's frame shifted so the remote's bottom end face is y = 0):
  X = width, Y = along the remote (up), Z = thickness (back 0, front T).
* Dock frame D: X = width, Y = depth (back +), Z = up from the table.
  R -> D is a 75 degree rotation about X (the remote leans back by LEAN) plus (0, 0, FLOOR_Z).
Geometry the remote is known by comes from ../layout.py and shell.py, so if the shell changes,
rerunning this re-checks the dock against it.
"""

from __future__ import annotations

import math
import os
import sys

import cadquery as cq

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import layout as Lo  # noqa: E402
import shell as S  # noqa: E402

OUT = os.path.join(HERE, "out")
W, L, T = Lo.W, Lo.L, Lo.T

LEAN = 15.0                         # degrees back from vertical
FLOOR_Z = 20.0                      # where the remote's back-bottom edge sits above the table
CLR = 0.45                          # remote to cradle, per side

# base (dock frame)
BASE_W, BASE_D, BASE_R = 72.0, 82.0, 14.0
BASE_Y = 1.0                        # footprint centre (front edge -40, back edge +42)
BASE_TOP = 16.0
SKIN = 2.4                          # walls and top of the hollow base
PLATE_T = 3.0                       # bottom plate; the body starts at its top
CEIL = BASE_TOP - SKIN              # 13.6

# cradle (remote frame)
CR_WALL = 3.2
CR_FRONT_H, CR_BACK_H = 3.5, 36.0   # wall height above the floor at the front / back face
CR_BELOW = 24.0                     # the cradle runs down into the base (trimmed at the plate)

# USB-C on the remote (from the shell)
USB_X, USB_Z = 0.0, S.USB_Z                     # 13.8 from the back face
MOUTH = L / 2 + Lo.USB_FRONT_Y                  # receptacle mouth, 2.4 in from the bottom face
FULL_MATE = 6.65                                # plug shell length past the overmould (Type-C spec)

# plug board (Adafruit 5978): board coordinates from its Eagle file
PB_W, PB_H, PB_T = 13.97, 12.70, 1.6
PB_PLUG_X = 6.985
PB_PLUG_OUT = 11.25                 # shell tip past the board edge (footprint outline)
PB_HOLES = [(2.54, 7.62), (11.43, 7.62)]        # 2.5 mm plated holes
PB_PADS_Y = 2.54                    # header row: pin 1 GND (right), pin 5 VBUS (left), top view
PLUG_SHELL = (8.25, 2.40)
LIP = 2.5                           # floor thickness at the plug = where the board edge stops
TIP = PB_PLUG_OUT - LIP             # plug tip above the floor (= the remote's bottom face)

# sled (remote frame): carries the plug board on its back face
SLED_X = 7.1
SLED_Z0, SLED_Z1 = USB_Z - 6.45, USB_Z - PB_T / 2       # board's back face lies on z = SLED_Z1
SLED_Y0 = -LIP - PB_H - 1.5                     # bottom (y) of the sled
CH_X, CH_Z0, CH_Z1 = 7.45, USB_Z - 6.85, USB_Z + 3.7           # channel the sled + board slide in (front side
                                                # has room for the wires and screw heads)

# socket board (Adafruit 4090) in the back wall: component side down, receptacle facing +Y
SB_W, SB_H = 20.32, 13.97
SB_HOLES = [(2.54, 11.43), (17.78, 11.43)]
SB_REC = (8.94, 7.35, 3.26)                     # CUSB31-CFM2AX body (w, depth, height)
SB_OVERHANG = 0.23
BACK_Y = BASE_Y + BASE_D / 2                    # 42.0, outer back face
SB_EDGE_Y = BACK_Y - 0.4 - SB_OVERHANG          # board edge; the receptacle mouth sits 0.4 inside the back face
SB_REC_Z = 7.0                                  # receptacle centre line
SB_BOARD_Z0 = SB_REC_Z + SB_REC[2] / 2          # board's component face (facing down)

M2_PILOT, M3_PILOT = 1.7, 2.6
PLATE_SCREWS = [(-27.0, -31.0), (27.0, -31.0), (-27.0, 33.0), (27.0, 33.0)]

PA12 = 1.01e-3                      # g/mm3 (MJF PA12)


# ------------------------------------------------------------------ frames
def to_dock(wp):
    return wp.rotate((0, 0, 0), (1, 0, 0), 90 - LEAN).translate((0, 0, FLOOR_Z))


def r2d(x, y, z):
    a = math.radians(90 - LEAN)
    return (x, y * math.cos(a) - z * math.sin(a), y * math.sin(a) + z * math.cos(a) + FLOOR_Z)


def prism_y(w, t, r, cx, cz, y0, y1):
    """Rounded-rect prism along the remote's length: x-width w, z-thickness t, from y0 to y1 (R)."""
    return S.rrect(w, t, r, -y1, y1 - y0, cx, cz).rotate((0, 0, 0), (1, 0, 0), 90)


def remote_outer(grow=0.0):
    """The remote's outside (R frame), optionally grown all round."""
    b = S.rrect(W + 2 * grow, L + 2 * grow, S.R_PLAN + grow, -grow, T + 2 * grow)
    b = b.faces(">Z").edges().fillet(S.TOP_FILLET + grow)
    b = b.faces("<Z").edges().fillet(S.BACK_FILLET + grow)
    return b.translate((0, L / 2 + grow, 0))


# ------------------------------------------------------------------ cradle
def slope_cut():
    """Everything above the cradle's sloped top (R frame): CR_FRONT_H at the front, CR_BACK_H at the back."""
    zf, zb = T + CLR + CR_WALL, -CLR - CR_WALL
    k = (CR_BACK_H - CR_FRONT_H) / (zb - zf)

    def y_at(z):
        return CR_FRONT_H + k * (z - zf)

    pts = [(y_at(zb - 10), zb - 10), (y_at(zf + 10), zf + 10), (300, zf + 10), (300, zb - 10)]
    return cq.Workplane("YZ").polyline(pts).close().extrude(60, both=True)


def cradle():
    w = W + 2 * (CLR + CR_WALL)
    t = T + 2 * (CLR + CR_WALL)
    blk = prism_y(w, t, 7.0, 0, T / 2, -CR_BELOW, CR_BACK_H + 5)
    blk = blk.cut(slope_cut())
    try:
        blk = blk.faces(">Y").edges().fillet(1.6)
    except Exception:
        pass
    return blk


def pocket():
    return remote_outer(CLR)           # floor at y = 0, CLR of room all round


# ------------------------------------------------------------------ body
def base_shell():
    b = S.rrect(BASE_W, BASE_D, BASE_R, PLATE_T, BASE_TOP - PLATE_T, 0, BASE_Y)
    b = b.faces(">Z").edges().fillet(4.0)
    return b


def interior():
    return S.rrect(BASE_W - 2 * SKIN, BASE_D - 2 * SKIN, BASE_R - SKIN, PLATE_T - 1, CEIL - PLATE_T + 1, 0, BASE_Y)


def socket_board_xy():
    """Board coordinates -> dock X, Y (board flipped, component side down)."""
    return lambda bx, by: (-(bx - SB_W / 2), SB_EDGE_Y - (SB_H - by))


def body():
    b = base_shell().union(to_dock(cradle()))
    b = b.intersect(cq.Workplane("XY").workplane(offset=PLATE_T).rect(400, 400).extrude(400))
    b = b.cut(interior())
    # sleeve guiding the sled, and bosses: added after hollowing
    b = b.union(to_dock(prism_y(2 * CH_X + 4.4, CH_Z1 - CH_Z0 + 4.4, 2.0, 0, (CH_Z0 + CH_Z1) / 2, -14.0, -LIP)))
    for x, y in PLATE_SCREWS:
        b = b.union(cq.Workplane("XY").workplane(offset=PLATE_T).center(x, y).circle(3.6).extrude(CEIL - PLATE_T + 0.5))
        b = b.cut(cq.Workplane("XY").workplane(offset=PLATE_T).center(x, y).circle(M3_PILOT / 2).extrude(8.5))
    xy = socket_board_xy()
    top = SB_BOARD_Z0 + 1.6
    for bx, by in SB_HOLES:
        x, y = xy(bx, by)
        b = b.union(cq.Workplane("XY").workplane(offset=top).center(x, y).circle(2.8).extrude(CEIL - top + 0.5))
        b = b.cut(cq.Workplane("XY").workplane(offset=top).center(x, y).circle(M2_PILOT / 2).extrude(4.6))
    # remote pocket, plug hole through the lip, sled channel
    b = b.cut(to_dock(pocket()))
    b = b.cut(to_dock(prism_y(PLUG_SHELL[0] + 0.75, PLUG_SHELL[1] + 0.8, 1.0, USB_X, USB_Z, -LIP - 1, 1.0)))
    b = b.cut(to_dock(prism_y(2 * CH_X, CH_Z1 - CH_Z0, 0.6, 0, (CH_Z0 + CH_Z1) / 2, -60, -LIP)))
    # back wall: receptacle window and a slot for the board edge
    rw, rd, rh = SB_REC
    b = b.cut(cq.Workplane("XZ").workplane(offset=-(BACK_Y + 1)).center(0, SB_REC_Z)
              .sketch().rect(rw + 0.7, rh + 0.7).vertices().fillet(0.9).finalize().extrude(SKIN + 2))
    b = b.cut(cq.Workplane("XY").workplane(offset=SB_BOARD_Z0 - 0.15)
              .center(0, BACK_Y - SKIN / 2 - 0.6).rect(SB_W + 0.6, SKIN + 0.4).extrude(1.6 + 0.3))
    return b


def plate():
    p = S.rrect(BASE_W, BASE_D, BASE_R, 0, PLATE_T, 0, BASE_Y)
    try:
        p = p.faces("<Z").edges().chamfer(0.6)
    except Exception:
        pass
    for x, y in PLATE_SCREWS:
        p = p.cut(cq.Workplane("XY").center(x, y).circle(1.7).extrude(PLATE_T))
        p = p.cut(cq.Workplane("XY").center(x, y).circle(3.1).extrude(1.8))      # pan-head counterbore
    # post under the sled: holds the plug board up against the lip when you push the remote in
    post = to_dock(prism_y(10.0, SLED_Z1 - SLED_Z0 - 1.0, 1.0, 0, (SLED_Z0 + SLED_Z1) / 2, -80, SLED_Y0 - 0.1))
    post = post.intersect(cq.Workplane("XY").workplane(offset=PLATE_T - 0.5).rect(200, 200).extrude(40))
    return p.union(post)


# ------------------------------------------------------------------ sled + boards
def pb_to_r(bx, by):
    """Plug-board coordinates -> remote frame (x, y); the board edge (by = PB_H) at y = -LIP."""
    return bx - PB_PLUG_X, -LIP - (PB_H - by)


def sled():
    s = prism_y(2 * SLED_X, SLED_Z1 - SLED_Z0, 1.0, 0, (SLED_Z0 + SLED_Z1) / 2, SLED_Y0, -LIP)
    # pocket for the plug housing / legs on the board's back, and for the header solder joints
    s = s.cut(prism_y(11.0, 2.0, 0.3, 0, SLED_Z1, -LIP - 3.6, -LIP + 1))
    pad_y = pb_to_r(0, PB_PADS_Y)[1]
    s = s.cut(prism_y(13.4, 1.8, 0.3, 0, SLED_Z1, pad_y - 1.6, pad_y + 1.6))
    for bx, by in PB_HOLES:
        x, y = pb_to_r(bx, by)
        s = s.cut(cq.Workplane("XZ").workplane(offset=-y).center(x, SLED_Z1 - 5.0).circle(M2_PILOT / 2).extrude(-5.2))
    return s


def plug_board():
    """Board + plug shell (R frame); used for the fit check and the renders."""
    return plug_board_body().union(plug_shell())


def plug_board_body():
    board = prism_y(PB_W, PB_T, 2.0, 0, USB_Z, -LIP - PB_H, -LIP)
    housing = prism_y(9.2, 3.1, 0.4, 0, USB_Z, -LIP - 2.4, -LIP)
    return board.union(housing)


def plug_shell():
    w, t = PLUG_SHELL
    return prism_y(w, t, t / 2 - 0.05, USB_X, USB_Z, -LIP, TIP)


def socket_board():
    xy = socket_board_xy()
    x0, y0 = xy(SB_W, 0)
    x1, y1 = xy(0, SB_H)
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    board = S.rrect(SB_W, SB_H, 2.0, SB_BOARD_Z0, 1.6, cx, cy)
    rw, rd, rh = SB_REC
    rec = S.rrect(rw, rd, 1.0, SB_REC_Z - rh / 2, rh, 0, SB_EDGE_Y + SB_OVERHANG - rd / 2)
    return board.union(rec)


# ------------------------------------------------------------------ fit check
def vol(a, b):
    return S.vol(a, b)


def mass(wp, density=PA12):
    return wp.val().Volume() * density


def fit_check(parts):
    rows = []

    def chk(label, a, b, limit=0.01):
        v = vol(a, b)
        rows.append((label, v, v <= limit))

    bd, pl, sl = parts["dock_body"], parts["dock_plate"], parts["dock_sled"]
    remote = to_dock(remote_outer())
    front, back = to_dock(S.front_shell().translate((0, L / 2, 0))), to_dock(S.back_shell().translate((0, L / 2, 0)))
    pb, sb = to_dock(plug_board()), socket_board()
    plug = to_dock(plug_shell())

    chk("remote vs dock body", remote, bd)
    chk("plug shell vs remote front shell (passes the USB-C opening)", plug, front)
    chk("plug shell vs remote back shell", plug, back)
    chk("plug board vs dock body", pb, bd)
    chk("plug board vs sled", pb, to_dock(sl), limit=0.05)
    chk("sled vs dock body", to_dock(sl), bd)
    chk("sled vs plate post", to_dock(sl), pl)
    chk("socket board vs dock body", sb, bd, limit=0.05)
    chk("socket board vs plate", sb, pl)
    chk("plate vs dock body", pl, bd)
    chk("remote vs plug board and plug housing (only the plug shell may enter)", remote, to_dock(plug_board_body()))
    for name in Lo.BUTTONS:
        cap_top = to_dock(S.cap_solid(name, 0.2, T - 0.1, T + Lo.CAP_RISE + 0.3).translate((0, L / 2, 0)))
        chk(f"button {name} vs dock body (must not be pressed when docked)", cap_top, bd)

    depth = TIP - MOUTH
    rows.append((f"plug insertion with the remote seated = {depth:.2f} mm (full mate {FULL_MATE} mm; "
                 f"VBUS/GND make long before)", 0, FULL_MATE - 0.6 <= depth <= FULL_MATE + 0.1))
    cap_low = Lo.ROW4_Y - 4.75 + L / 2
    front_wall = CR_FRONT_H + (CR_BACK_H - CR_FRONT_H) * (CR_WALL + CLR) / (T + 2 * (CR_WALL + CLR))
    rows.append((f"bottom-row buttons start {cap_low:.1f} mm up the remote, cradle front wall reaches "
                 f"{front_wall:.1f} mm", 0, cap_low - front_wall > 1.5))
    skin = SKIN / 2 + 0.6 - (SKIN + 0.4) / 2
    rows.append((f"back wall left outside the socket-board slot = {skin:.2f} mm", 0, skin >= 0.35))
    lift = r2d(0, 0, 0)[2] - BASE_TOP
    rows.append((f"remote's lowest edge {lift:.1f} mm above the base top", 0, lift > 1.0))

    # balance: remote + dock centre of mass vs the footprint
    m_shell = mass(front) + mass(back)
    m_remote = m_shell + 62.0             # module + PCB + battery + caps + motor, rough
    com_r = r2d(0, L / 2, T / 2)
    m_dock = mass(bd) + mass(pl) + mass(to_dock(sl))
    cy = (m_remote * com_r[1] + m_dock * BASE_Y) / (m_remote + m_dock)
    back_edge = BASE_Y + BASE_D / 2
    rows.append((f"remote ~{m_remote:.0f} g, printed dock ~{m_dock:.0f} g: centre of mass {back_edge - cy:.1f} mm "
                 f"inside the back edge (remote alone {back_edge - com_r[1]:.1f} mm)", 0, back_edge - com_r[1] > 10))
    free = (interior().val().Volume() - vol(interior(), bd)) / 1000.0
    rows.append((f"room for stick-on weights inside the base ~{free:.0f} cm3 (wheel-balance steel: "
                 f"~{free * 0.45 * 7.8:.0f} g filling under half of it)", 0, True))
    return rows


def main(render=False):
    os.makedirs(OUT, exist_ok=True)
    parts = {"dock_body": body(), "dock_plate": plate(), "dock_sled": sled()}
    for name, wp in parts.items():
        cq.exporters.export(wp, os.path.join(OUT, f"{name}.step"))
        cq.exporters.export(wp, os.path.join(OUT, f"{name}.stl"), tolerance=0.03, angularTolerance=0.1)
    # stand-ins for the renders, in the dock frame
    stand = {
        "standin_dock_remote_front": to_dock(S.front_shell().translate((0, L / 2, 0))),
        "standin_dock_remote_back": to_dock(S.back_shell().translate((0, L / 2, 0))),
        "standin_dock_plugboard": to_dock(plug_board()),
        "standin_dock_socketboard": socket_board(),
        "standin_dock_sled": to_dock(parts["dock_sled"]),
    }
    for name, wp in stand.items():
        cq.exporters.export(wp, os.path.join(OUT, f"{name}.stl"), tolerance=0.05, angularTolerance=0.15)

    rows = fit_check(parts)
    bad = [r for r in rows if not r[2]]
    with open(os.path.join(OUT, "dock_fit_check.txt"), "w") as f:
        for label, v, ok in rows:
            f.write(f"{'OK ' if ok else 'BAD'}  {label}" + (f"  ({v:.3f} mm3)" if v else "") + "\n")
    print(f"dock fit check: {len(rows) - len(bad)} ok, {len(bad)} problems")
    for label, v, ok in rows:
        print(" ", "OK " if ok else "BAD", label, f"({v:.3f} mm3)" if v else "")
    if render:
        import render_dock
        render_dock.main()


if __name__ == "__main__":
    main("--render" in sys.argv)
