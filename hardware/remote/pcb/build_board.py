"""Generate the Marquee remote button PCB (KiCad 7) from layout.py.

Run with the system Python that has KiCad's pcbnew:
    /usr/bin/python3 build_board.py            -> marquee_remote_unrouted.kicad_pcb

The circuit (see ../README.md for the full description):
* 14 Omron D2FC micro-switches -> TCA9555 I2C expander (0x27, internal 100k pull-ups),
  INT -> ESP32 GPIO1 (deep-sleep wake). Pin 1 = signal, pin 2 = GND, pin 3 = dummy.
* Backlight: 14 amber 0603 LEDs + 680R from +3V3, low-side AO3400A on GPIO8 (PWM).
* IR: 3 mm 940 nm LED + 22R from VBAT, AO3400A on GPIO7 (RMT).
* Vibration: coin motor pads, AO3400A on GPIO38, flyback diode.
* USB-C (HRO TYPE-C-31-M-12) -> module header VBUS/D+/D- (charges through the module's
  ETA6098), 5.1k CC pull-downs, USBLC6-2SC6 ESD.
* Battery: PicoBlade/MX1.25 2-pin -> header pin 2 (VBAT).
* The module's 2x17 header pins pass through J1 and are soldered (J1 is not populated).
"""

from __future__ import annotations

import math
import os
import sys

import pcbnew

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import layout as Lo  # noqa: E402

LIBS = "/usr/share/kicad/footprints"
OWN = os.path.join(HERE, "marquee_remote.pretty")
mm = pcbnew.FromMM

board = pcbnew.BOARD()
OCCUPIED: list[tuple[float, float, float, float, str]] = []   # remote-frame rects


# ------------------------------------------------------------------ helpers
def P(x, y):
    """Remote frame (Y up) -> KiCad board coordinates (y down)."""
    return pcbnew.VECTOR2I(mm(x), mm(-y))


NETS: dict[str, pcbnew.NETINFO_ITEM] = {}


def net(name):
    if name not in NETS:
        n = pcbnew.NETINFO_ITEM(board, name)
        board.Add(n)
        NETS[name] = n
    return NETS[name]


def place(lib, name, ref, value, x, y, deg=0.0, nets=None, layer_back=False, bom=True, lcsc=None, mpn=None):
    path = OWN if lib == "own" else os.path.join(LIBS, lib + ".pretty")
    fp = pcbnew.FootprintLoad(path, name)
    if fp is None:
        raise RuntimeError(f"footprint {lib}:{name} not found")
    fp.SetReference(ref)
    fp.SetValue(value)
    board.Add(fp)
    fp.SetPosition(P(x, y))
    fp.SetOrientationDegrees(deg)
    if layer_back:
        fp.Flip(fp.GetPosition(), False)
    for pad in fp.Pads():
        n = (nets or {}).get(pad.GetNumber())
        if n:
            pad.SetNet(net(n))
    if not bom:
        fp.SetAttributes(fp.GetAttributes() | pcbnew.FP_EXCLUDE_FROM_BOM | pcbnew.FP_EXCLUDE_FROM_POS_FILES)
    if lcsc:
        fp.SetProperty("LCSC", lcsc)
    if mpn:
        fp.SetProperty("MPN", mpn)
    # remember the courtyard as occupied
    bb = fp.GetBoundingBox(False, False)
    x0, x1 = pcbnew.ToMM(bb.GetLeft()), pcbnew.ToMM(bb.GetRight())
    y0, y1 = -pcbnew.ToMM(bb.GetBottom()), -pcbnew.ToMM(bb.GetTop())
    OCCUPIED.append((x0, y0, x1, y1, ref))
    return fp


def free(rect, ignore=()):
    x0, y0, x1, y1 = rect
    # inside the board outline (with rounded corners)
    m = 0.6
    if x0 < -Lo.PCB_HALF_W + m or x1 > Lo.PCB_HALF_W - m or y0 < Lo.PCB_BOTTOM_Y + m or y1 > Lo.PCB_TOP_Y - m:
        return False
    r = Lo.PCB_CORNER_R
    for cx in (-Lo.PCB_HALF_W + r, Lo.PCB_HALF_W - r):
        for cy in (Lo.PCB_BOTTOM_Y + r, Lo.PCB_TOP_Y - r):
            for px in (x0, x1):
                for py in (y0, y1):
                    if (px - cx) * (cx - (Lo.PCB_HALF_W if cx > 0 else -Lo.PCB_HALF_W)) < 0 and \
                       (py - cy) * (cy - (Lo.PCB_TOP_Y if cy > 0 else Lo.PCB_BOTTOM_Y)) < 0 and \
                       math.hypot(px - cx, py - cy) > r - m:
                        return False
    for ox0, oy0, ox1, oy1, ref in OCCUPIED:
        if ref in ignore:
            continue
        if not (x1 <= ox0 or ox1 <= x0 or y1 <= oy0 or oy1 <= y0):
            return False
    return True


def find_spot(cx, cy, w, h, max_r=8.0, ok=lambda x, y: True, step=0.25):
    """Closest free point to (cx, cy) for a w x h part (remote frame)."""
    best = None
    n = int(max_r / step)
    for i in range(-n, n + 1):
        for j in range(-n, n + 1):
            x, y = cx + i * step, cy + j * step
            d = math.hypot(x - cx, y - cy)
            if d > max_r or (best and d >= best[0]):
                continue
            if not ok(x, y):
                continue
            if free((x - w / 2, y - h / 2, x + w / 2, y + h / 2)):
                best = (d, x, y)
    return best[1:] if best else None


# ------------------------------------------------------------------ board setup
def outline():
    r = Lo.PCB_CORNER_R
    x0, x1 = -Lo.PCB_HALF_W, Lo.PCB_HALF_W
    y0, y1 = Lo.PCB_BOTTOM_Y, Lo.PCB_TOP_Y

    def seg(a, b):
        s = pcbnew.PCB_SHAPE(board)
        s.SetShape(pcbnew.SHAPE_T_SEGMENT)
        s.SetStart(P(*a)); s.SetEnd(P(*b))
        s.SetLayer(pcbnew.Edge_Cuts); s.SetWidth(mm(0.1))
        board.Add(s)

    def arc(c, start, mid, end):
        s = pcbnew.PCB_SHAPE(board)
        s.SetShape(pcbnew.SHAPE_T_ARC)
        s.SetArcGeometry(P(*start), P(*mid), P(*end))
        s.SetLayer(pcbnew.Edge_Cuts); s.SetWidth(mm(0.1))
        board.Add(s)

    seg((x0 + r, y0), (x1 - r, y0)); seg((x1, y0 + r), (x1, y1 - r))
    seg((x1 - r, y1), (x0 + r, y1)); seg((x0, y1 - r), (x0, y0 + r))
    k = r * (1 - math.cos(math.radians(45)))
    arc(None, (x1 - r, y0), (x1 - k, y0 + k), (x1, y0 + r))
    arc(None, (x1, y1 - r), (x1 - k, y1 - k), (x1 - r, y1))
    arc(None, (x0 + r, y1), (x0 + k, y1 - k), (x0, y1 - r))
    arc(None, (x0, y0 + r), (x0 + k, y0 + k), (x0 + r, y0))


def rules():
    ds = board.GetDesignSettings()
    ds.SetCopperLayerCount(2)
    ds.m_TrackMinWidth = mm(0.15)
    ds.m_ViasMinSize = mm(0.5)
    ds.m_MinThroughDrill = mm(0.3)
    ds.m_MinClearance = mm(0.15)
    ds.m_CopperEdgeClearance = mm(0.2)
    nc = ds.m_NetSettings.m_DefaultNetClass
    nc.SetClearance(mm(0.2)); nc.SetTrackWidth(mm(0.25))
    nc.SetViaDiameter(mm(0.6)); nc.SetViaDrill(mm(0.3))
    try:
        pw = pcbnew.NETCLASS("Power")
        pw.SetClearance(mm(0.2)); pw.SetTrackWidth(mm(0.5))
        pw.SetViaDiameter(mm(0.8)); pw.SetViaDrill(mm(0.4))
        ds.m_NetSettings.m_NetClasses["Power"] = pw
        for n in ("GND", "+3V3", "VBAT", "VBUS", "IR_K", "IR_A", "MOT_N", "BL_K"):
            ds.m_NetSettings.m_NetClassLabelAssignments[n] = {"Power"}
    except Exception as e:  # API differs between KiCad builds; default widths still pass DRC
        print("netclass setup skipped:", e)


# ------------------------------------------------------------------ parts
def place_all(rots):
    # module header (not populated: the module's pins pass through)
    px, py = Lo.header_pin_xy(1)
    hdr_nets = {str(k): v for k, v in Lo.HEADER.items()}
    hdr_nets.update({"3": "BTN_INT", "13": "IR_G_IN", "15": "BL_PWM", "19": "MOT_PWM", "31": "VBUS",
                     "27": "USB_DP", "29": "USB_DN", "2": "VBAT", "20": "SDA", "22": "SCL"})
    keep = {"GND", "+3V3", "VBAT", "VBUS", "USB_DP", "USB_DN", "SDA", "SCL", "BTN_INT", "IR_G_IN", "BL_PWM", "MOT_PWM"}
    hdr_nets = {k: v for k, v in hdr_nets.items() if v in keep}
    place("Connector_PinHeader_2.54mm", "PinHeader_2x17_P2.54mm_Vertical", "J1", "AMOLED_module_header",
          px, py, 180, hdr_nets, bom=False)

    # module standoff holes (screws from the back into the brass standoffs)
    k = 1
    for sx in (-1, 1):
        for y in Lo.MOD_HOLE_Y:
            place("MountingHole", "MountingHole_2.2mm_M2_Pad_Via", f"H{k}", "M2 to module standoff",
                  sx * Lo.MOD_HOLE_DX, y, 0, {"1": "GND"}, bom=False)
            k += 1
    # shell screw bosses
    for (x, y) in SHELL_SCREWS:
        place("MountingHole", "MountingHole_2.2mm_M2", f"H{k}", "M2 to front shell boss", x, y, 0, bom=False)
        k += 1

    # switches
    for i, (name, (x, y, port)) in enumerate(Lo.BUTTONS.items(), start=1):
        ox, oy = Lo.switch_origin((x, y), rots[name])
        place("own", "SW_Omron_D2FC", f"SW{i}", f"D2FC {name}", ox, oy, rots[name],
              {"1": f"BTN_{name}", "2": "GND"}, lcsc="C5157566", mpn="D2FC-F-7N(20M)")

    # USB-C at the bottom edge, mouth down
    usb_cy = Lo.USB_FRONT_Y + 3.7
    usb = {"A1": "GND", "B1": "GND", "A12": "GND", "B12": "GND", "S1": "GND",
           "A4": "VBUS", "B4": "VBUS", "A9": "VBUS", "B9": "VBUS",
           "A6": "USB_DP", "B6": "USB_DP", "A7": "USB_DN", "B7": "USB_DN", "A5": "CC1", "B5": "CC2"}
    place("Connector_USB", "USB_C_Receptacle_HRO_TYPE-C-31-M-12", "J2", "USB-C", 0, usb_cy, 0, usb,
          lcsc="C165948", mpn="TYPE-C-31-M-12")

    # IR LED at the top edge, lens up through the window in the top wall
    ir_pad_y = Lo.L / 2 - Lo.WALL + 1.0 - 6.62
    place("LED_THT", "LED_D3.0mm_Horizontal_O1.27mm_Z2.0mm", "D15", "IR 940nm 3mm", 1.27, ir_pad_y, 180,
          {"1": "IR_K", "2": "IR_A"}, mpn="IR204C-A (Everlight) or any 3mm 940nm")


def place_support():
    """Small parts: found automatically in the free areas, roughly where they belong."""
    # nothing under the AMOLED module (only 3.5 mm to its back components)
    OCCUPIED.append((-Lo.GLASS_W / 2 - 0.3, Lo.GLASS_BOTTOM - 0.3, Lo.GLASS_W / 2 + 0.3, Lo.GLASS_TOP + 0.3, "MODULE"))
    for (x, y) in SHELL_SCREWS:
        OCCUPIED.append((x - SHELL_BOSS_R, y - SHELL_BOSS_R, x + SHELL_BOSS_R, y + SHELL_BOSS_R, "BOSS"))
    # TCA9555 right of the D-pad's top half
    spot = find_spot(16.0, -14.0, 7.0, 8.4, 6)
    tca = {"1": "BTN_INT", "2": "+3V3", "3": "+3V3", "21": "+3V3", "12": "GND", "24": "+3V3", "22": "SCL", "23": "SDA"}
    for name, (x, y, port) in Lo.BUTTONS.items():
        bank, bit = int(port[1]), int(port[2])
        tca[str((4 + bit) if bank == 0 else (13 + bit))] = f"BTN_{name}"
    tca["19"] = "BTN_SPARE16"; tca["20"] = "BTN_SPARE17"
    place("Package_SO", "TSSOP-24_4.4x7.8mm_P0.65mm", "U1", "TCA9555PWR", spot[0], spot[1], 0, tca,
          lcsc="C465732", mpn="TCA9555PWR")
    small("C1", "100nF", "Capacitor_SMD", "C_0402_1005Metric", spot[0] + 4.5, spot[1], {"1": "+3V3", "2": "GND"}, "C1525")
    small("R1", "10k", "Resistor_SMD", "R_0402_1005Metric", spot[0] - 4.5, spot[1], {"1": "+3V3", "2": "BTN_INT"}, "C25744")

    # 3V3 bulk near the header, VBAT bulk near the IR LED
    small("C2", "10uF", "Capacitor_SMD", "C_0603_1608Metric", -12.0, 6.0, {"1": "+3V3", "2": "GND"}, "C19702")
    small("C3", "22uF", "Capacitor_SMD", "C_0805_2012Metric", 7.0, 72.0, {"1": "VBAT", "2": "GND"}, "C45783")

    # IR driver at the top edge
    small("Q2", "AO3400A", "Package_TO_SOT_SMD", "SOT-23", -6.0, 72.0, {"1": "IR_G", "2": "GND", "3": "IR_K"}, "C20917")
    small("R20", "22R 1206", "Resistor_SMD", "R_1206_3216Metric", 5.5, 72.5, {"1": "VBAT", "2": "IR_A"}, "C343961")
    small("R21", "100R", "Resistor_SMD", "R_0402_1005Metric", -9.5, 72.0, {"1": "IR_G_IN", "2": "IR_G"}, "C25076")
    small("R22", "100k", "Resistor_SMD", "R_0402_1005Metric", -9.5, 70.5, {"1": "IR_G", "2": "GND"}, "C25741")

    # backlight + motor drivers on the left edge strip
    small("Q1", "AO3400A", "Package_TO_SOT_SMD", "SOT-23", -20.5, -6.5, {"1": "BL_G", "2": "GND", "3": "BL_K"}, "C20917")
    small("R18", "100R", "Resistor_SMD", "R_0402_1005Metric", -21.5, -9.0, {"1": "BL_PWM", "2": "BL_G"}, "C25076")
    small("R19", "100k", "Resistor_SMD", "R_0402_1005Metric", -19.0, -9.0, {"1": "BL_G", "2": "GND"}, "C25741")
    small("Q3", "AO3400A", "Package_TO_SOT_SMD", "SOT-23", -20.5, -20.0, {"1": "MOT_G", "2": "GND", "3": "MOT_N"}, "C20917")
    small("R23", "100R", "Resistor_SMD", "R_0402_1005Metric", -21.5, -17.5, {"1": "MOT_PWM", "2": "MOT_G"}, "C25076")
    small("R24", "100k", "Resistor_SMD", "R_0402_1005Metric", -19.0, -17.5, {"1": "MOT_G", "2": "GND"}, "C25741")
    small("D16", "1N4148WS", "Diode_SMD", "D_SOD-323", -20.5, -22.5, {"1": "+3V3", "2": "MOT_N"}, "C2128")
    small("C4", "10uF", "Capacitor_SMD", "C_0603_1608Metric", -17.5, -21.0, {"1": "+3V3", "2": "GND"}, "C19702")
    # coin-motor wire pads on the BACK (the motor is stuck to the back shell right below them)
    for ref, val, n, (x, y) in (("TP1", "MOT+", "+3V3", Lo.MOTOR_PADS[0]), ("TP2", "MOT-", "MOT_N", Lo.MOTOR_PADS[1])):
        place("TestPoint", "TestPoint_Pad_2.0x2.0mm", ref, val, x, y, 0, {"1": n}, layer_back=True, bom=False)

    # battery connector: through-hole MX1.25/PicoBlade mounted on the BACK, facing the battery;
    # hand-soldered from the front (placed first so the USB passives work around it)
    fp = pcbnew.FootprintLoad(os.path.join(LIBS, "Connector_Molex.pretty"), "Molex_PicoBlade_53047-0210_1x02_P1.25mm_Vertical")
    bb = fp.GetBoundingBox(False, False)
    spot = find_spot(-11.0, -70.5, pcbnew.ToMM(bb.GetWidth()) + 0.3, pcbnew.ToMM(bb.GetHeight()) + 0.3, 9.0, step=0.1)
    place("Connector_Molex", "Molex_PicoBlade_53047-0210_1x02_P1.25mm_Vertical", "J3", "BAT_MX1.25_back",
          spot[0], spot[1], 0, {"1": "VBAT", "2": "GND"}, layer_back=True, mpn="Molex 53047-0210")

    # USB support near the connector
    small("U2", "USBLC6-2SC6", "Package_TO_SOT_SMD", "SOT-23-6", 8.5, -70.5,
          {"1": "USB_DP", "2": "GND", "3": "USB_DN", "4": "USB_DN", "5": "VBUS", "6": "USB_DP"}, "C7519")
    small("R2", "5.1k", "Resistor_SMD", "R_0402_1005Metric", -6.6, -69.5, {"1": "CC1", "2": "GND"}, "C25905")
    small("R3", "5.1k", "Resistor_SMD", "R_0402_1005Metric", -6.6, -71.2, {"1": "CC2", "2": "GND"}, "C25905")
    small("C5", "1uF", "Capacitor_SMD", "C_0402_1005Metric", 6.0, -68.0, {"1": "VBUS", "2": "GND"}, "C52923")

    # spare expander inputs
    small("TP3", "P16", "TestPoint", "TestPoint_Pad_1.0x1.0mm", 20.5, -8.0, {"1": "BTN_SPARE16"}, None, bom=False)
    small("TP4", "P17", "TestPoint", "TestPoint_Pad_1.0x1.0mm", 20.5, -10.0, {"1": "BTN_SPARE17"}, None, bom=False)


def small(ref, value, lib, name, x, y, nets, lcsc, deg=0, bom=True, search=True):
    fp = pcbnew.FootprintLoad(os.path.join(LIBS, lib + ".pretty"), name)
    bb = fp.GetBoundingBox(False, False)
    w, h = pcbnew.ToMM(bb.GetWidth()) + 0.3, pcbnew.ToMM(bb.GetHeight()) + 0.3
    if search:
        spot = find_spot(x, y, w, h, 9.0, step=0.1)
        if spot is None:
            raise RuntimeError(f"no room for {ref} near ({x}, {y})")
        x, y = spot
    return place(lib, name, ref, value, x, y, deg, nets, bom=bom, lcsc=lcsc)


def _size(lib, name):
    fp = pcbnew.FootprintLoad(os.path.join(LIBS, lib + ".pretty"), name)
    bb = fp.GetBoundingBox(False, False)
    return pcbnew.ToMM(bb.GetWidth()) + 0.1, pcbnew.ToMM(bb.GetHeight()) + 0.1


def place_backlight():
    """One amber LED per button, inside the cap's footprint but off the switch body."""
    lw, lh = _size("LED_SMD", "LED_0603_1608Metric")
    rw, rh = _size("Resistor_SMD", "R_0402_1005Metric")
    for i, (name, (x, y, port)) in enumerate(Lo.BUTTONS.items(), start=1):
        ok = cap_region(name, x, y)
        spot, deg = find_spot(x, y, lw, lh, 7.0, ok, step=0.1), 0
        if spot is None:
            spot, deg = find_spot(x, y, lh, lw, 7.0, ok, step=0.1), 90
        if spot is None:
            raise RuntimeError(f"no room for the {name} backlight LED")
        place("LED_SMD", "LED_0603_1608Metric", f"D{i}", "amber 0603", spot[0], spot[1], deg,
              {"1": "BL_K", "2": f"BL_A{i}"}, lcsc="C84269")
        rs = find_spot(spot[0], spot[1] - 1.5, rw, rh, 8.0, step=0.1)
        place("Resistor_SMD", "R_0402_1005Metric", f"R{3 + i}", "680R", rs[0], rs[1], 0,
              {"1": "+3V3", "2": f"BL_A{i}"}, lcsc="C25130")


def cap_region(name, cx, cy):
    """Light must come up under the cap it belongs to."""
    if name in ("UP", "DOWN", "LEFT", "RIGHT"):
        ang0 = math.atan2(cy - Lo.DPAD_Y, cx)

        def ok(x, y):
            r = math.hypot(x, y - Lo.DPAD_Y)
            a = math.atan2(y - Lo.DPAD_Y, x)
            da = abs((a - ang0 + math.pi) % (2 * math.pi) - math.pi)
            return Lo.DPAD_R_IN + 1.2 < r < Lo.DPAD_R_OUT - 1.2 and da < math.radians(36)
        return ok
    if name == "OK":
        return lambda x, y: math.hypot(x - cx, y - cy) < Lo.OK_R - 1.2
    if name in ("VOLDN", "MUTE", "VOLUP"):
        hw = (13 if name != "MUTE" else 10) / 2
        return lambda x, y: abs(x - cx) < hw and abs(y - cy) < 4.3
    r = (10.5 if name in ("BACK", "HOME", "PLAY") else 9.5) / 2 - 0.2
    return lambda x, y: math.hypot(x - cx, y - cy) < r


def zones():
    for layer in (pcbnew.F_Cu, pcbnew.B_Cu):
        z = pcbnew.ZONE(board)
        z.SetLayer(layer)
        z.SetNet(net("GND"))
        z.SetLocalClearance(mm(0.3))
        z.SetMinThickness(mm(0.25))
        z.SetPadConnection(pcbnew.ZONE_CONNECTION_THERMAL)
        z.SetThermalReliefGap(mm(0.3))
        z.SetThermalReliefSpokeWidth(mm(0.4))
        z.SetIsFilled(False)
        poly = z.Outline()
        poly.NewOutline()
        for x, y in ((-30, -80), (30, -80), (30, 80), (-30, 80)):
            poly.Append(mm(x), mm(-y))
        board.Add(z)


def tidy_silk():
    """Silk references only on parts a person handles; values stay on the fab layer."""
    for fp in board.GetFootprints():
        ref = fp.GetReference()
        fp.Value().SetLayer(pcbnew.F_Fab)
        if ref == "J1":
            fp.SetZoneConnection(pcbnew.ZONE_CONNECTION_FULL)
        keep = ref.startswith(("SW", "J", "TP")) or ref in ("D15",)
        r = fp.Reference()
        if keep:
            r.SetTextSize(pcbnew.VECTOR2I(mm(0.8), mm(0.8)))
            r.SetTextThickness(mm(0.12))
        else:
            r.SetLayer(pcbnew.F_Fab)
            r.SetTextSize(pcbnew.VECTOR2I(mm(0.5), mm(0.5)))
            r.SetTextThickness(mm(0.08))
        if ref.startswith("H"):
            r.SetVisible(False)


# shell screw bosses (chosen from the layout plot: clear of switches and caps)
# Back-shell screws pass through the PCB into bosses on the front shell, clamping the stack.
SHELL_SCREWS = Lo.SHELL_SCREWS
SHELL_BOSS_R = Lo.SHELL_BOSS_R


def tidy_silk():
    """Silk references only on parts a person handles; values stay on the fab layer."""
    for fp in board.GetFootprints():
        ref = fp.GetReference()
        fp.Value().SetLayer(pcbnew.F_Fab)
        if ref == "J1":
            fp.SetZoneConnection(pcbnew.ZONE_CONNECTION_FULL)
        keep = ref.startswith(("SW", "J", "TP")) or ref in ("D15",)
        r = fp.Reference()
        if keep:
            r.SetTextSize(pcbnew.VECTOR2I(mm(0.8), mm(0.8)))
            r.SetTextThickness(mm(0.12))
        else:
            r.SetLayer(pcbnew.F_Fab)
            r.SetTextSize(pcbnew.VECTOR2I(mm(0.5), mm(0.5)))
            r.SetTextThickness(mm(0.08))
        if ref.startswith("H"):
            r.SetVisible(False)


def main():
    rots = Lo.solve_switch_rotations(0.6)
    if rots is None:
        raise SystemExit("switch layout has no solution")
    outline()
    rules()
    place_all(rots)
    place_backlight()
    place_support()
    zones()
    tidy_silk()
    out = os.path.join(HERE, "marquee_remote_unrouted.kicad_pcb")
    board.Save(out)
    print("saved", out, "footprints:", len(board.GetFootprints()), "nets:", board.GetNetCount())
    return rots


if __name__ == "__main__":
    main()
