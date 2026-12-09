#!/usr/bin/env bash
# Rebuild every remote deliverable from layout.py.
# Needs: KiCad 7 (pcbnew Python + kicad-cli), Java 21 + Freerouting 2.1, CadQuery + PyVista, xvfb-run.
set -euo pipefail
cd "$(dirname "$0")"
KPY=/usr/bin/python3        # the Python that has KiCad's pcbnew module

$KPY pcb/build_board.py                 # place parts, assign nets
$KPY pcb/route.py                       # Freerouting + repair + ground pour + DRC
$KPY pcb/export_fab.py                  # gerbers, BOM, CPL, board pictures
python3 cad/shell.py                    # shell + caps (STEP/STL) + fit check
xvfb-run -a python3 cad/render_shell.py # pictures
python3 cad/dock.py                     # charging dock + its fit check
xvfb-run -a python3 cad/render_dock.py  # dock pictures

# collect what you upload to JLC
rm -rf order && mkdir -p order/pcb order/print/caps order/print/dock order/pictures
cp pcb/fab/marquee_remote_gerbers.zip pcb/fab/bom_jlc.csv pcb/fab/cpl_jlc.csv pcb/fab/hand_solder.csv order/pcb/
cp cad/out/front.step cad/out/back.step order/print/
cp cad/out/cap_*.step order/print/caps/
cp cad/out/dock_body.step cad/out/dock_plate.step cad/out/dock_sled.step order/print/dock/
cp pcb/fab/board_top.png pcb/fab/board_bottom.png cad/out/shell_*.png cad/out/dock_*.png order/pictures/
cp cad/out/fit_check.txt cad/out/dock_fit_check.txt order/
echo "done: see order/"
