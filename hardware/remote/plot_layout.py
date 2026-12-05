"""Plot the button-PCB layout (front view) to check fit."""
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Circle, FancyBboxPatch, Rectangle

import layout as Lo


def plot(rots, out, extra=None):
    fig, ax = plt.subplots(figsize=(6, 16))
    ax.add_patch(FancyBboxPatch((-Lo.PCB_HALF_W, Lo.PCB_BOTTOM_Y), 2 * Lo.PCB_HALF_W, Lo.PCB_TOP_Y - Lo.PCB_BOTTOM_Y,
                                boxstyle=f"round,pad=0,rounding_size={Lo.PCB_CORNER_R}", fc="#1f5f3a", ec="k", alpha=0.25))
    ax.add_patch(FancyBboxPatch((-Lo.W / 2, -Lo.L / 2), Lo.W, Lo.L, boxstyle="round,pad=0,rounding_size=10", fc="none", ec="#888", ls="--"))
    ax.add_patch(Rectangle((-Lo.GLASS_W / 2, Lo.GLASS_BOTTOM), Lo.GLASS_W, Lo.GLASS_H, fc="#3355aa", alpha=0.12, ec="#3355aa"))
    for sx in (-1, 1):
        for y in Lo.MOD_HOLE_Y:
            ax.add_patch(Circle((sx * Lo.MOD_HOLE_DX, y), 1.1, fc="gold", ec="k"))
    for n in range(1, 35):
        x, y = Lo.header_pin_xy(n)
        ax.add_patch(Circle((x, y), 0.5, fc="k"))
    ax.text(*Lo.header_pin_xy(1), " 1", fontsize=6, va="center")
    ax.add_patch(Rectangle(Lo.USB_KEEPOUT[:2], Lo.USB_KEEPOUT[2] - Lo.USB_KEEPOUT[0], Lo.USB_KEEPOUT[3] - Lo.USB_KEEPOUT[1], fc="#aaa", ec="k"))
    for name, (x, y, port) in Lo.BUTTONS.items():
        r = Lo.switch_rect((x, y), rots[name])
        ax.add_patch(Rectangle(r[:2], r[2] - r[0], r[3] - r[1], fc="#ddd", ec="k", lw=0.8))
        for p in Lo.SW_PINS_LOCAL:
            ox, oy = Lo.switch_origin((x, y), rots[name])
            px, py = Lo.rot(p, rots[name])
            ax.add_patch(Circle((ox + px, oy + py), 0.6, fc="#c80", ec="none"))
        ax.add_patch(Circle((x, y), 0.6, fc="red"))
        ax.text(x, y + 1.2, name, fontsize=6, ha="center")
    for item in (extra or []):
        kind, *a = item
        if kind == "rect":
            (x0, y0, x1, y1), color = a
            ax.add_patch(Rectangle((x0, y0), x1 - x0, y1 - y0, fc=color, ec="k", lw=0.5, alpha=0.8))
        elif kind == "circle":
            (x, y, r), color = a
            ax.add_patch(Circle((x, y), r, fc=color, ec="k", lw=0.5))
    ax.set_xlim(-30, 30); ax.set_ylim(-82, 82); ax.set_aspect("equal"); ax.grid(alpha=0.3)
    fig.savefig(out, dpi=110, bbox_inches="tight")


if __name__ == "__main__":
    rots = Lo.solve_switch_rotations(float(sys.argv[1]) if len(sys.argv) > 1 else 0.6)
    plot(rots, "layout.png")
