"""Fabrication outputs for JLCPCB from the routed board.

    /usr/bin/python3 export_fab.py      -> fab/gerbers.zip, fab/bom_jlc.csv, fab/cpl_jlc.csv, fab/hand_solder.csv, fab/*.png

JLC assembles the SMD parts on the top side (and, optionally, the through-hole switches).
Parts in HAND are left out of the JLC BOM (listed in hand_solder.csv) and soldered by you: the IR LED (D15), the battery connector
(J3, back side) and the module's header pins (J1).
"""

from __future__ import annotations

import csv
import os
import shutil
import subprocess
import zipfile

import pcbnew

HERE = os.path.dirname(os.path.abspath(__file__))
BOARD = os.path.join(HERE, "marquee_remote.kicad_pcb")
FAB = os.path.join(HERE, "fab")
LAYERS = "F.Cu,B.Cu,F.Paste,B.Paste,F.SilkS,B.SilkS,F.Mask,B.Mask,Edge.Cuts"
HAND = {"D15", "J3"}

# JLC's placement machine references some packages at a different angle than KiCad.
ROT_FIX = {"SOT-23": 180, "SOT-23-6": 180, "TSSOP-24": 270}


def run(*args):
    subprocess.run(args, check=True, capture_output=True, text=True)


def gerbers():
    gdir = os.path.join(FAB, "gerbers")
    shutil.rmtree(gdir, ignore_errors=True)
    os.makedirs(gdir)
    run("kicad-cli", "pcb", "export", "gerbers", "--layers", LAYERS, "--subtract-soldermask",
        "--no-x2", "-o", gdir + "/", BOARD)
    run("kicad-cli", "pcb", "export", "drill", "--format", "excellon", "--drill-origin", "absolute",
        "--excellon-units", "mm", "--generate-map", "--map-format", "gerberx2", "-o", gdir + "/", BOARD)
    z = os.path.join(FAB, "marquee_remote_gerbers.zip")
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in sorted(os.listdir(gdir)):
            zf.write(os.path.join(gdir, f), f)
    return z, sorted(os.listdir(gdir))


def bom_and_cpl():
    board = pcbnew.LoadBoard(BOARD)
    groups: dict[tuple, list] = {}
    cpl = []
    for fp in board.GetFootprints():
        ref = fp.GetReference()
        attrs = fp.GetAttributes()
        if attrs & pcbnew.FP_EXCLUDE_FROM_BOM:
            continue
        props = fp.GetProperties()
        lcsc = props.get("LCSC", "")
        mpn = props.get("MPN", "")
        pkg = fp.GetFPID().GetLibItemName().wx_str()
        val = mpn if ref.startswith("SW") else fp.GetValue()      # one line for all 14 switches
        key = (val, pkg, lcsc, mpn, ref in HAND)
        groups.setdefault(key, []).append(ref)
        if ref in HAND or not lcsc:
            continue
        pos = fp.GetPosition()
        rot = fp.GetOrientationDegrees()
        for k, fix in ROT_FIX.items():
            if pkg.startswith(k + "_") or pkg == k:
                rot = (rot + fix) % 360
        cpl.append([ref, f"{pcbnew.ToMM(pos.x):.3f}mm", f"{-pcbnew.ToMM(pos.y):.3f}mm",
                    "Bottom" if fp.IsFlipped() else "Top", f"{rot:.0f}"])

    def natural(r):
        import re
        m = re.match(r"([A-Z]+)(\d+)", r)
        return (m.group(1), int(m.group(2))) if m else (r, 0)

    # JLC rejects a BOM line whose designators are missing from the CPL, so the parts you
    # solder yourself go in their own list instead.
    bom_path = os.path.join(FAB, "bom_jlc.csv")
    hand_path = os.path.join(FAB, "hand_solder.csv")
    with open(bom_path, "w", newline="") as f, open(hand_path, "w", newline="") as fh:
        w = csv.writer(f)
        wh = csv.writer(fh)
        w.writerow(["Comment", "Designator", "Footprint", "LCSC Part #"])
        wh.writerow(["Part", "Designator", "Footprint", "MPN", "Qty"])
        for (val, pkg, lcsc, mpn, hand), refs in sorted(groups.items(), key=lambda kv: natural(sorted(kv[1], key=natural)[0])):
            refs = sorted(refs, key=natural)
            if hand or not lcsc:
                wh.writerow([val, ",".join(refs), pkg, mpn, len(refs)])
            else:
                w.writerow([val, ",".join(refs), pkg, lcsc])
    cpl_path = os.path.join(FAB, "cpl_jlc.csv")
    with open(cpl_path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["Designator", "Mid X", "Mid Y", "Layer", "Rotation"])
        for row in sorted(cpl, key=lambda r: natural(r[0])):
            w.writerow(row)
    return bom_path, cpl_path


def pictures():
    out = []
    for name, layers in (("top", "F.Cu,F.SilkS,F.Mask,Edge.Cuts"), ("bottom", "B.Cu,B.SilkS,Edge.Cuts")):
        svg = os.path.join(FAB, f"board_{name}.svg")
        png = os.path.join(FAB, f"board_{name}.png")
        args = ["kicad-cli", "pcb", "export", "svg", "--layers", layers, "--exclude-drawing-sheet",
                "--page-size-mode", "2", "-o", svg, BOARD]
        if name == "bottom":
            args.insert(-1, "--mirror")
        subprocess.run(args, capture_output=True)
        subprocess.run(["rsvg-convert", "-b", "white", "-h", "1800", svg, "-o", png], check=True)
        os.remove(svg)
        out.append(png)
    return out


if __name__ == "__main__":
    os.makedirs(FAB, exist_ok=True)
    z, files = gerbers()
    print(z, files)
    print(*bom_and_cpl())
    print(*pictures())
