"""Shared geometry for the Marquee remote: shell, AMOLED module, button PCB.

Remote frame (mm): X = width (right +), Y = length (top of remote +), origin at the
centre of the outline. KiCad uses y-down, so a board coordinate is (X, -Y).

Sources:
* AMOLED module: Waveshare ESP32-S3-Touch-AMOLED-2.41 V2 outline drawing.
* D2FC switch: Omron datasheet (pins 5.08 mm pitch, OP 6.9 mm) and the plunger
  position from three independent KiCad footprints (lambdakb/kicad-lkbd,
  davidweber/my_lib, kosma/usb-c-everywhere): 1.95-3.3 mm from the middle pin
  towards pin 1. We use 2.3 mm and a 4.5 mm long pusher under each cap.
"""

from __future__ import annotations

import itertools
import math

# ----------------------------------------------------------------- shell
W, L, T = 52.0, 156.0, 22.5
WALL = 2.0

LIP_T = 0.8                                  # front lip over the glass border: glass front sits this far down
CAP_RISE = 1.8                               # caps stand this far proud of the front face

# Back-shell screws (M2 x 16 thread-forming) pass through the PCB into bosses on the front shell
SHELL_SCREWS = [(-20.0, -14.0), (-20.0, -39.5), (20.0, -37.0), (-17.0, 72.8), (17.0, 72.8)]
SHELL_BOSS_R = 2.4

# Back side (battery side). The battery goes in the lower half, where the back shell has a pocket;
# the coin vibration motor is stuck to the back shell behind the screen, under its two wire pads.
BATTERY = (35.0, 53.5, 6.5)                  # pocket for a 603450-size LiPo with its protection board (W x L x T)
BATTERY_CENTER_Y = -36.0
PIN_STICKOUT = 2.0                           # switch leads below the PCB, untrimmed (they sit over the battery)
J3_XY = (-11.0, -70.5)                       # battery connector on the back of the PCB (pin 1 = +)
MOTOR_XY = (6.0, 40.0)                       # 10 mm coin motor (e.g. 1027)
MOTOR_PADS = [(0.0, 44.0), (0.0, 41.0)]      # +, - (bottom side)

# ----------------------------------------------------------------- AMOLED module (front view)
GLASS_W, GLASS_H = 44.72, 61.56
GLASS_TOP = L / 2 - 8.0                      # 70.0
GLASS_BOTTOM = GLASS_TOP - GLASS_H           # 8.44
MOD_HOLE_DX = GLASS_W / 2 - 4.11             # 18.25 (holes 36.50 apart)
MOD_HOLE_Y = (GLASS_BOTTOM + 5.28, GLASS_BOTTOM + 5.28 + 51.0)   # 13.72, 64.72
MOD_GLASS_TO_PCB_BACK = 6.0                  # glass front -> back of the module PCB
STANDOFF = 3.5                               # brass standoffs on the module's back

# 2x17 header. Seen from the front it is on the left; pin 1 is the inner column, bottom row.
HDR_OUTER_X = -MOD_HOLE_DX + 1.23            # -17.02
HDR_INNER_X = HDR_OUTER_X + 2.54             # -14.48
HDR_PIN1_Y = MOD_HOLE_Y[0] + 5.18            # 18.90


def header_pin_xy(n: int) -> tuple[float, float]:
    row = (n - 1) // 2
    x = HDR_INNER_X if n % 2 else HDR_OUTER_X
    return x, HDR_PIN1_Y + row * 2.54


# Header pinout (Waveshare schematic V2.0, J8)
HEADER = {
    1: "GND", 2: "VBAT", 3: "IO1", 4: "GND", 5: "IO2", 6: "EXIO5", 7: "IO4", 8: "EXIO6",
    9: "IO5", 10: "EXIO7", 11: "IO6", 12: "TXD", 13: "IO7", 14: "RXD", 15: "IO8", 16: "+3V3",
    17: "IO18", 18: "GND", 19: "IO38", 20: "SDA", 21: "IO39", 22: "SCL", 23: "IO40", 24: "IO42",
    25: "IO41", 26: "IO45", 27: "USB_DP", 28: "IO46", 29: "USB_DN", 30: "+3V3", 31: "VBUS",
    32: "+3V3", 33: "GND", 34: "GND",
}

# ----------------------------------------------------------------- button PCB stack-up
# z measured from the back of the remote (0) to the front face (T)
GLASS_FRONT_Z = T - LIP_T                     # 21.7
MOD_PCB_BACK_Z = GLASS_FRONT_Z - MOD_GLASS_TO_PCB_BACK   # 15.7
PCB_TOP_Z = MOD_PCB_BACK_Z - STANDOFF        # 12.2 (button PCB top copper)
PCB_THICK = 1.6
PCB_BOTTOM_Z = PCB_TOP_Z - PCB_THICK         # 10.6
SW_BODY_H = 6.5                              # D2FC body height above the PCB
SW_OP = 6.9                                  # operating position above the PCB
SW_FP = 7.35                                 # free position (max)

PCB_HALF_W = 23.5
PCB_TOP_Y = 75.0
PCB_BOTTOM_Y = -74.3
PCB_CORNER_R = 7.0

# ----------------------------------------------------------------- caps (front view)
COL = 15.0
ROW1_Y, DPAD_Y, ROW3_Y, ROW4_Y = -1.5, -27.0, -52.0, -63.2
DPAD_R_OUT, DPAD_R_IN, OK_R = 17.0, 8.0, 6.0
DPAD_GAP = 2.0                               # between D-pad segments (leaves 1.5 mm plate spokes)
DPAD_MID = (DPAD_R_OUT + DPAD_R_IN) / 2      # where the arrow keys press

# name -> (x, y, TCA9555 port)
BUTTONS = {
    "BACK":  (-COL, ROW1_Y, "P05"),
    "HOME":  (0.0, ROW1_Y, "P06"),
    "PLAY":  (COL, ROW1_Y, "P07"),
    "UP":    (0.0, DPAD_Y + DPAD_MID, "P00"),
    "DOWN":  (0.0, DPAD_Y - DPAD_MID, "P01"),
    "LEFT":  (-DPAD_MID, DPAD_Y, "P02"),
    "RIGHT": (DPAD_MID, DPAD_Y, "P03"),
    "OK":    (0.0, DPAD_Y, "P04"),
    "VOLDN": (-COL, ROW3_Y, "P11"),
    "MUTE":  (0.0, ROW3_Y, "P12"),
    "VOLUP": (COL, ROW3_Y, "P10"),
    "POWER": (-COL, ROW4_Y, "P13"),
    "C1":    (0.0, ROW4_Y, "P14"),
    "C2":    (COL, ROW4_Y, "P15"),
}

# ----------------------------------------------------------------- D2FC switch
SW_BODY = (12.8, 5.8)
SW_PLUNGER_LOCAL = (-2.3, 0.0)               # from the middle pin, towards pin 1
SW_PINS_LOCAL = [(-5.08, 0.0), (0.0, 0.0), (5.08, 0.0)]   # 1 = signal, 2 = GND, 3 = dummy


def rot(p, deg):
    a = math.radians(deg)
    return (p[0] * math.cos(a) - p[1] * math.sin(a), p[0] * math.sin(a) + p[1] * math.cos(a))


def switch_origin(cap_xy, deg):
    """Footprint origin (middle pin) so that the plunger lands on the cap centre."""
    px, py = rot(SW_PLUNGER_LOCAL, deg)
    return cap_xy[0] - px, cap_xy[1] - py


def switch_rect(cap_xy, deg, grow=0.0):
    ox, oy = switch_origin(cap_xy, deg)
    w, h = SW_BODY
    if deg % 180:
        w, h = h, w
    return (ox - w / 2 - grow, oy - h / 2 - grow, ox + w / 2 + grow, oy + h / 2 + grow)


# ----------------------------------------------------------------- keep-outs (front view)
USB_FRONT_Y = -(L / 2 - WALL) + 0.4                                 # receptacle mouth, just inside the wall
USB_DEPTH = 7.35                                                    # HRO TYPE-C-31-M-12 body depth
USB_KEEPOUT = (-4.9, USB_FRONT_Y, 4.9, USB_FRONT_Y + USB_DEPTH + 1.3)   # incl. the SMD pad row behind the shell
TALL_LIMIT_Y = GLASS_BOTTOM - 0.6                                   # tall parts must stay below


def overlaps(a, b):
    return not (a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1])


def inside_board(r):
    return r[0] >= -PCB_HALF_W + 0.8 and r[2] <= PCB_HALF_W - 0.8 and r[1] >= PCB_BOTTOM_Y + 0.8 and r[3] <= TALL_LIMIT_Y


def solve_switch_rotations(clearance=0.8):
    """Pick a rotation per switch so bodies don't collide (backtracking)."""
    names = list(BUTTONS)
    choice: dict[str, int] = {}

    def ok(name, deg):
        r = switch_rect(BUTTONS[name][:2], deg, clearance / 2)
        if not inside_board(switch_rect(BUTTONS[name][:2], deg)):
            return False
        if overlaps(r, USB_KEEPOUT):
            return False
        for other, d in choice.items():
            if overlaps(r, switch_rect(BUTTONS[other][:2], d, clearance / 2)):
                return False
        return True

    def bt(i):
        if i == len(names):
            return True
        for deg in (0, 180, 90, 270):
            if ok(names[i], deg):
                choice[names[i]] = deg
                if bt(i + 1):
                    return True
                del choice[names[i]]
        return False

    return dict(choice) if bt(0) else None


if __name__ == "__main__":
    sol = solve_switch_rotations()
    print(sol)
