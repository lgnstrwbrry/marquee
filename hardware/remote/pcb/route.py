"""Autoroute the board with Freerouting, then pour ground and run DRC.

    /usr/bin/python3 route.py            -> marquee_remote.kicad_pcb + drc.json

Needs Java and the Freerouting jar (FREEROUTING_JAR, default /opt/freerouting/freerouting.jar).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys

import pcbnew

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "marquee_remote_unrouted.kicad_pcb")
OUT = os.path.join(HERE, "marquee_remote.kicad_pcb")
DSN = os.path.join(HERE, "build", "marquee_remote.dsn")
SES = os.path.join(HERE, "build", "marquee_remote.ses")
JAR = os.environ.get("FREEROUTING_JAR", "/opt/freerouting/freerouting.jar")
POWER = ["GND", "+3V3", "VBAT", "VBUS", "IR_A", "IR_K", "BL_K", "MOT_N"]


def export_dsn():
    board = pcbnew.LoadBoard(SRC)
    for z in list(board.Zones()):
        board.Remove(z)
    tmp = os.path.join(HERE, "build", "nozones.kicad_pcb")
    board.Save(tmp)
    board = pcbnew.LoadBoard(tmp)
    if not pcbnew.ExportSpecctraDSN(board, DSN):
        raise SystemExit("DSN export failed")
    patch_classes(DSN)


def patch_classes(path):
    text = open(path).read()
    # move the power nets into the Power class (0.5 mm tracks, 0.8 mm vias)
    m = re.search(r'\(class kicad_default ""(.*?)\(circuit', text, re.S)
    names = m.group(1).split()
    keep = [n for n in names if n not in POWER]
    text = text.replace(m.group(0), '(class kicad_default "" ' + " ".join(keep) + "\n      (circuit")
    text = text.replace("(class Power\n", "(class Power " + " ".join(POWER) + "\n")
    open(path, "w").write(text)


def autoroute(dsn=DSN, ses=SES):
    if os.path.exists(ses):
        os.remove(ses)
    cmd = ["java", "-jar", JAR, "--gui.enabled=false", "--router.max_passes=40", "--router.job_timeout=00:04:00",            "--api_server.enabled=false", "--usage_and_diagnostic_data.disable_analytics=true", "-de", dsn, "-do", ses]
    print(" ".join(cmd))
    log = os.path.join(HERE, "build", "freerouting.log")
    with open(log, "w") as lf:
        subprocess.run(cmd, stdout=lf, stderr=subprocess.STDOUT, text=True, timeout=600)
    passes = re.findall(r"pass #\d+ .*?score of [\d.]+(?: \(\d+ unrouted\))?", open(log).read())
    print(passes[-1] if passes else open(log).read()[-2000:])
    if not os.path.exists(ses):
        raise SystemExit("Freerouting produced no session file")


def _sexp(text):
    """Tiny s-expression reader (enough for Specctra session files)."""
    tokens = re.findall(r'\(|\)|"[^"]*"|[^\s()]+', text)
    stack, cur = [], []
    for t in tokens:
        if t == "(":
            stack.append(cur); cur = []
        elif t == ")":
            done, cur = cur, stack.pop(); cur.append(done)
        else:
            cur.append(t.strip('"'))
    return cur[0]


def import_ses(board, path, only=None):
    """KiCad 7's ImportSpecctraSES only works inside the editor, so apply the session here."""
    tree = _sexp(open(path).read())
    routes = next(x for x in tree if isinstance(x, list) and x[0] == "routes")
    res = next(x for x in routes if isinstance(x, list) and x[0] == "resolution")
    scale = 1000.0 / float(res[2]) if res[1] == "um" else 1.0       # -> nm
    layers = {"F.Cu": pcbnew.F_Cu, "B.Cu": pcbnew.B_Cu}
    nets = board.GetNetsByName()
    nw = nv = 0

    def pt(x, y):
        return pcbnew.VECTOR2I(int(round(float(x) * scale)), int(round(-float(y) * scale)))

    netout = next(x for x in routes if isinstance(x, list) and x[0] == "network_out")
    for n in netout[1:]:
        if only is not None and n[1] not in only:
            continue
        net = nets[n[1]]
        for item in n[2:]:
            if item[0] == "wire":
                p = item[1]
                layer, width, xy = p[1], int(float(p[2]) * scale), p[3:]
                pts = [pt(xy[i], xy[i + 1]) for i in range(0, len(xy), 2)]
                for a, b in zip(pts, pts[1:]):
                    t = pcbnew.PCB_TRACK(board)
                    t.SetStart(a); t.SetEnd(b); t.SetWidth(width)
                    t.SetLayer(layers[layer]); t.SetNet(net)
                    board.Add(t); nw += 1
            elif item[0] == "via":
                m = re.search(r"_(\d+):(\d+)_um", item[1])
                v = pcbnew.PCB_VIA(board)
                v.SetPosition(pt(item[2], item[3]))
                v.SetWidth(int(m.group(1)) * 1000); v.SetDrill(int(m.group(2)) * 1000)
                v.SetLayerPair(pcbnew.F_Cu, pcbnew.B_Cu); v.SetNet(net)
                board.Add(v); nv += 1
    print(f"imported {nw} track segments, {nv} vias")
    remove_dangling(board)


def remove_dangling(board):
    """Freerouting leaves a few stubs; drop segments with a free end until none remain."""
    def key(p):
        return (round(p.x / 2000), round(p.y / 2000))          # 2 um grid

    removed = 0
    while True:
        anchors: dict = {}
        tracks = [t for t in board.GetTracks() if t.GetClass() == "PCB_TRACK"]
        for t in board.GetTracks():
            if t.GetClass() == "PCB_VIA":
                anchors.setdefault((t.GetNetCode(), "*"), []).append(t)
        ends: dict = {}
        for t in tracks:
            for p in (t.GetStart(), t.GetEnd()):
                ends[(t.GetNetCode(), t.GetLayer(), key(p))] = ends.get((t.GetNetCode(), t.GetLayer(), key(p)), 0) + 1
        dead = []
        for t in tracks:
            for p in (t.GetStart(), t.GetEnd()):
                if ends[(t.GetNetCode(), t.GetLayer(), key(p))] > 1:
                    continue
                hit = any(pad.HitTest(p) and pad.GetNetCode() == t.GetNetCode() and pad.IsOnLayer(t.GetLayer())
                          for pad in board.GetPads())
                hit = hit or any(v.HitTest(p) for v in anchors.get((t.GetNetCode(), "*"), []))
                # T-junction: this end lands on the middle of another segment of the same net
                hit = hit or any(o is not t and o.GetNetCode() == t.GetNetCode() and o.GetLayer() == t.GetLayer()
                                 and o.HitTest(p) for o in tracks)
                if not hit:
                    dead.append(t)
                    break
        for v in [t for t in board.GetTracks() if t.GetClass() == "PCB_VIA"]:
            layers = {t.GetLayer() for t in tracks if t.GetNetCode() == v.GetNetCode()
                      and (v.HitTest(t.GetStart()) or v.HitTest(t.GetEnd()))}
            on_pad = any(p.GetNetCode() == v.GetNetCode() and p.HitTest(v.GetPosition()) for p in board.GetPads())
            if len(layers) < 2 and not on_pad:
                dead.append(v)
        if not dead:
            break
        for t in dead:
            board.Remove(t)
        removed += len(dead)
    print("removed dangling segments:", removed)


def unconnected_nets(board, path):
    pcbnew.WriteDRCReport(board, path, pcbnew.EDA_UNITS_MILLIMETRES, True)
    text = open(path).read()
    part = text.split("unconnected pads **", 1)[1].split("** Found", 1)[0]
    return set(re.findall(r"\[([^\]]+)\] (?:of|on)", part))


def finish():
    board = pcbnew.LoadBoard(SRC)
    import_ses(board, SES)
    if not board.Zones():
        for z in pcbnew.LoadBoard(SRC).Zones():
            board.Add(z.Duplicate())
    filler = pcbnew.ZONE_FILLER(board)
    filler.Fill(board.Zones())
    board.Save(OUT)
    print("saved", OUT, "tracks:", len(board.GetTracks()))
    # close whatever the session file left open (see repair.py)
    subprocess.run([sys.executable, os.path.join(HERE, "repair.py"), OUT, OUT], check=True)


def drc():
    """KiCad 7's CLI has no DRC; the Python API does."""
    rpt = os.path.join(HERE, "build", "drc.rpt")
    board = pcbnew.LoadBoard(OUT)
    pcbnew.WriteDRCReport(board, rpt, pcbnew.EDA_UNITS_MILLIMETRES, True)
    text = open(rpt).read()
    kinds: dict[str, int] = {}
    for k in re.findall(r"^\[(\w+)\]", text, re.M):
        kinds[k] = kinds.get(k, 0) + 1
    unconnected = re.search(r"Found (\d+) unconnected pads", text)
    print(unconnected.group(0), kinds)
    electrical = {k for k in kinds if not k.startswith(("silk", "lib_footprint"))}
    if int(unconnected.group(1)) or electrical:
        raise SystemExit(f"DRC failed: {sorted(electrical)}")
    return kinds


def check():
    """Import the current session into a fresh board and report incomplete nets (JSON on stdout)."""
    board = pcbnew.LoadBoard(SRC)
    import_ses(board, SES)
    tmp = os.path.join(HERE, "build", "check.kicad_pcb")
    board.Save(tmp)
    missing = unconnected_nets(pcbnew.LoadBoard(tmp), os.path.join(HERE, "build", "check.rpt"))
    print("MISSING " + json.dumps(sorted(missing)))


def best_of(attempts=5):
    """Freerouting 2.1 sometimes drops a few wires when it writes the session file. Route again
    until a session imports with every pad connected (keeping the best one seen)."""
    best = None
    for i in range(attempts):
        autoroute()
        r = subprocess.run([sys.executable, __file__, "check"], capture_output=True, text=True)
        line = [x for x in r.stdout.splitlines() if x.startswith("MISSING ")]
        missing = json.loads(line[-1][8:]) if line else ["?"]
        print(f"attempt {i}: incomplete nets {missing or 'none'}")
        if best is None or len(missing) < best[0]:
            best = (len(missing), open(SES).read())
        if not missing:
            break
    open(SES, "w").write(best[1])
    return best[0]


if __name__ == "__main__":
    os.makedirs(os.path.join(HERE, "build"), exist_ok=True)
    steps = sys.argv[1:] or ["dsn", "route", "finish", "drc"]
    if "check" in steps:
        check()
        sys.exit(0)
    if "dsn" in steps:
        export_dsn()
    if "route" in steps:
        best_of()
    if "finish" in steps:
        finish()
    if "drc" in steps:
        drc()
