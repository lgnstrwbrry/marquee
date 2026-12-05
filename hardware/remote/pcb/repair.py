"""Finish the connections Freerouting's session file left open, with a small grid router.

Freerouting 2.1 reports a complete route but sometimes drops a few wires when it writes the
.ses file. This routes whatever is still open: for every net, copper is grouped into connected
islands and A* on a 0.1 mm two-layer grid joins them (45-degree moves, vias where they fit).

    /usr/bin/python3 repair.py in.kicad_pcb out.kicad_pcb
"""

from __future__ import annotations

import heapq
import math
import sys

import numpy as np
import pcbnew
from PIL import Image, ImageDraw
from scipy import ndimage

RES = 0.1                      # mm per cell
CLEAR = 0.23                   # copper clearance (rule 0.2 + margin for the 0.1 mm grid)
HOLE_CLEAR = 0.3               # drill to copper (rule 0.25)
EDGE = 0.25                    # copper to board edge
POWER = {"GND", "+3V3", "VBAT", "VBUS", "IR_A", "IR_K", "BL_K", "MOT_N"}
VIA_COST = 60
LAYERS = (pcbnew.F_Cu, pcbnew.B_Cu)
nm = pcbnew.FromMM
mmf = pcbnew.ToMM


class Grid:
    def __init__(self, board, res=None):
        global RES
        if res:
            RES = res
        bb = board.GetBoardEdgesBoundingBox()
        self.x0, self.y0 = mmf(bb.GetLeft()) - 0.5, mmf(bb.GetTop()) - 0.5
        self.nx = int((mmf(bb.GetWidth()) + 1) / RES) + 1
        self.ny = int((mmf(bb.GetHeight()) + 1) / RES) + 1

    def cell(self, x_nm, y_nm):
        return (int(round((mmf(x_nm) - self.x0) / RES)), int(round((mmf(y_nm) - self.y0) / RES)))

    def pos(self, i, j):
        return pcbnew.VECTOR2I(nm(self.x0 + i * RES), nm(self.y0 + j * RES))

    def blank(self):
        return Image.new("1", (self.nx, self.ny), 0)

    def draw_poly(self, img, polyset):
        d = ImageDraw.Draw(img)
        for k in range(polyset.OutlineCount()):
            ol = polyset.Outline(k)
            pts = [((mmf(ol.CPoint(i).x) - self.x0) / RES, (mmf(ol.CPoint(i).y) - self.y0) / RES)
                   for i in range(ol.PointCount())]
            if len(pts) >= 3:
                d.polygon(pts, fill=1, outline=1)


def _capsule(a, b, r, n=16):
    """Polygon of a round-ended segment (a == b gives a circle). Coordinates in nm."""
    ps = pcbnew.SHAPE_POLY_SET()
    ps.NewOutline()
    ang = math.atan2(b.y - a.y, b.x - a.x)
    r = r / math.cos(math.pi / (2 * n))                 # polygon circumscribes the arc
    for c, a0 in ((b, ang - math.pi / 2), (a, ang + math.pi / 2)):
        for k in range(n + 1):
            t = a0 + math.pi * k / n
            ps.Append(int(c.x + r * math.cos(t)), int(c.y + r * math.sin(t)))
    return ps


def item_poly(item, layer, inflate):
    cls = item.GetClass()
    if cls == "PCB_TRACK":
        return _capsule(item.GetStart(), item.GetEnd(), item.GetWidth() / 2 + nm(inflate))
    if cls == "PCB_VIA":
        p = item.GetPosition()
        return _capsule(p, p, item.GetWidth() / 2 + nm(inflate))
    ps = pcbnew.SHAPE_POLY_SET()
    item.TransformShapeToPolygon(ps, layer, int(nm(inflate + 0.005)), int(nm(0.005)))
    return ps


def copper_items(board):
    out = []
    for fp in board.GetFootprints():
        for p in fp.Pads():
            out.append(p)
    out += list(board.GetTracks())
    return out


def on_layer(item, layer):
    return item.IsOnLayer(layer)


def islands(board, netcode):
    """Connected groups of copper items of one net (pads, tracks, vias)."""
    items = [i for i in copper_items(board) if i.GetNetCode() == netcode]
    n = len(items)
    parent = list(range(n))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    polys = {}
    for k, it in enumerate(items):
        for L in LAYERS:
            if on_layer(it, L):
                polys[(k, L)] = item_poly(it, L, 0.0)
    for a in range(n):
        for b in range(a + 1, n):
            for L in LAYERS:
                if (a, L) in polys and (b, L) in polys:
                    pa, pb = polys[(a, L)], polys[(b, L)]
                    inter = pcbnew.SHAPE_POLY_SET(pa)
                    inter.BooleanIntersection(pb, pcbnew.SHAPE_POLY_SET.PM_FAST)
                    if inter.OutlineCount():
                        parent[find(a)] = find(b)
                        break
    groups: dict[int, list] = {}
    for k in range(n):
        groups.setdefault(find(k), []).append(items[k])
    return list(groups.values())


def obstacle_maps(board, grid, netcode, half_w, via_r):
    """Per layer: cells where a track centre (or a via centre) of this net may not go."""
    track_block = {L: grid.blank() for L in LAYERS}
    via_block = {L: grid.blank() for L in LAYERS}
    for it in copper_items(board):
        if it.GetNetCode() == netcode:
            continue
        for L in LAYERS:
            if on_layer(it, L):
                grid.draw_poly(track_block[L], item_poly(it, L, CLEAR + half_w))
                grid.draw_poly(via_block[L], item_poly(it, L, CLEAR + via_r))
    for fp in board.GetFootprints():
        for p in fp.Pads():
            if p.GetNetCode() == netcode and not p.GetDrillSize().x:
                for L in LAYERS:
                    if on_layer(p, L):
                        grid.draw_poly(via_block[L], item_poly(p, L, via_r))
    # holes of every pad and NPTH (drills cut through both layers)
    for fp in board.GetFootprints():
        for p in fp.Pads():
            if p.GetDrillSize().x and p.GetNetCode() != netcode:
                for L in LAYERS:
                    r = mmf(p.GetDrillSize().x) / 2 + HOLE_CLEAR
                    c = grid.cell(p.GetPosition().x, p.GetPosition().y)
                    for img, extra in ((track_block[L], half_w), (via_block[L], via_r)):
                        rr = (r + extra) / RES
                        ImageDraw.Draw(img).ellipse([c[0] - rr, c[1] - rr, c[0] + rr, c[1] + rr], fill=1)
    # board edge
    edge = pcbnew.SHAPE_POLY_SET()
    board.GetBoardPolygonOutlines(edge)
    inside = grid.blank()
    grid.draw_poly(inside, edge)
    inside = np.array(inside, dtype=bool)
    out = {}
    for L in LAYERS:
        tb = np.array(track_block[L], dtype=bool) | ~ndimage.binary_erosion(inside, iterations=int(math.ceil((EDGE + half_w) / RES)))
        vb = np.array(via_block[L], dtype=bool) | ~ndimage.binary_erosion(inside, iterations=int(math.ceil((EDGE + via_r) / RES)))
        out[L] = (tb, vb)
    return out


def island_cells(grid, group, layer):
    img = grid.blank()
    for it in group:
        if on_layer(it, layer):
            grid.draw_poly(img, item_poly(it, layer, 0.0))
    return np.array(img, dtype=bool)


def astar(grid, maps, src, dst):
    """src/dst: dict layer -> bool array (cells). Returns [(i, j, layerIndex), ...]."""
    tb = [maps[L][0] for L in LAYERS]
    vb = [maps[L][1] for L in LAYERS]
    targets = [np.argwhere(dst[L]) for L in LAYERS]
    tpts = np.vstack([t for t in targets if len(t)]) if any(len(t) for t in targets) else None
    if tpts is None:
        return None
    # heuristic: distance to the nearest target cell (coarse: bounding centre)
    tc = tpts.mean(axis=0)
    tr = np.max(np.hypot(tpts[:, 0] - tc[0], tpts[:, 1] - tc[1]))

    def h(i, j):
        return max(0.0, math.hypot(j - tc[0], i - tc[1]) - tr)   # arrays are [row=j][col=i]

    openq = []
    g = {}
    came = {}
    for li, L in enumerate(LAYERS):
        for j, i in np.argwhere(src[L]):
            node = (int(i), int(j), li)
            g[node] = 0.0
            heapq.heappush(openq, (h(i, j), 0.0, node))
    moves = [(1, 0, 1.0), (-1, 0, 1.0), (0, 1, 1.0), (0, -1, 1.0),
             (1, 1, 1.414), (1, -1, 1.414), (-1, 1, 1.414), (-1, -1, 1.414)]
    ny, nx = tb[0].shape
    seen = set()
    while openq:
        f, gc, node = heapq.heappop(openq)
        if node in seen:
            continue
        seen.add(node)
        i, j, li = node
        if dst[LAYERS[li]][j, i] and gc > 0:
            path = [node]
            while path[-1] in came:
                path.append(came[path[-1]])
            return path[::-1]
        cand = []
        for di, dj, c in moves:
            ni, nj = i + di, j + dj
            if 0 <= ni < nx and 0 <= nj < ny:
                free = not tb[li][nj, ni] or src[LAYERS[li]][nj, ni] or dst[LAYERS[li]][nj, ni]
                if free:
                    cand.append(((ni, nj, li), c))
        other = 1 - li
        if not vb[0][j, i] and not vb[1][j, i]:
            cand.append(((i, j, other), VIA_COST))
        for nb, c in cand:
            ng = gc + c
            if ng < g.get(nb, 1e18):
                g[nb] = ng
                came[nb] = node
                heapq.heappush(openq, (ng + h(nb[0], nb[1]), ng, nb))
    return None


def emit(board, grid, net, path, width, via_d, via_drill):
    """Turn a cell path into straight segments and vias."""
    def flush(a, b, li):
        if a[:2] == b[:2]:
            return
        t = pcbnew.PCB_TRACK(board)
        t.SetStart(grid.pos(a[0], a[1])); t.SetEnd(grid.pos(b[0], b[1]))
        t.SetWidth(nm(width)); t.SetLayer(LAYERS[li]); t.SetNet(net)
        board.Add(t)

    start = path[0]
    prev = path[0]
    d = None
    for node in path[1:]:
        if node[2] != prev[2]:                       # via
            flush(start, prev, prev[2])
            v = pcbnew.PCB_VIA(board)
            v.SetPosition(grid.pos(node[0], node[1]))
            v.SetWidth(nm(via_d)); v.SetDrill(nm(via_drill))
            v.SetLayerPair(pcbnew.F_Cu, pcbnew.B_Cu); v.SetNet(net)
            board.Add(v)
            start, prev, d = node, node, None
            continue
        nd = (node[0] - prev[0], node[1] - prev[1])
        if d is not None and nd != d:
            flush(start, prev, prev[2])
            start = prev
        d = nd
        prev = node
    flush(start, prev, prev[2])


def open_nets(b):
    """Nets the DRC reports as unconnected (zones filled)."""
    import re
    import tempfile
    pcbnew.ZONE_FILLER(b).Fill(b.Zones())
    rpt = tempfile.mktemp(suffix=".rpt")
    pcbnew.WriteDRCReport(b, rpt, pcbnew.EDA_UNITS_MILLIMETRES, True)
    part = open(rpt).read().split("unconnected pads **", 1)[1].split("** Found", 1)[0]
    return set(re.findall(r"\[([^\]]+)\] (?:of|on)", part))


def repair(path_in, path_out):
    global CLEAR, RES
    board = pcbnew.LoadBoard(path_in)       # (a second LoadBoard in one process misbehaves in KiCad 7)
    todo = open_nets(board)
    print("open nets:", sorted(todo))
    zones = list(board.Zones())
    for z in zones:
        board.Remove(z)
    grid = Grid(board)
    fixed = 0
    for netcode, net in sorted(board.GetNetsByNetcode().items()):
        if netcode == 0:
            continue
        name = net.GetNetname()
        if name not in todo or name == "GND":       # GND is joined by the pours
            continue
        power = name in POWER
        width = 0.3 if power else 0.2
        via_d, via_drill = (0.7, 0.35) if power else (0.6, 0.3)
        for _ in range(40):
            groups = islands(board, netcode)
            if len(groups) <= 1:
                break
            maps = obstacle_maps(board, grid, netcode, width / 2, via_d / 2)
            groups.sort(key=len, reverse=True)
            src = {L: island_cells(grid, groups[1], L) for L in LAYERS}
            dst = {L: np.zeros_like(src[L]) for L in LAYERS}
            for gr in groups[:1] + groups[2:]:
                for L in LAYERS:
                    dst[L] |= island_cells(grid, gr, L)
            p = astar(grid, maps, src, dst)
            if p is None and RES > 0.06:
                # tight spot (e.g. between USB-C pads): retry on a 0.05 mm grid at the bare rule
                keep = (CLEAR, RES)
                CLEAR = 0.205
                fine = Grid(board, 0.05)
                fmaps = obstacle_maps(board, fine, netcode, width / 2, via_d / 2)
                fsrc = {L: island_cells(fine, groups[1], L) for L in LAYERS}
                fdst = {L: np.zeros_like(fsrc[L]) for L in LAYERS}
                for gr in groups[:1] + groups[2:]:
                    for L in LAYERS:
                        fdst[L] |= island_cells(fine, gr, L)
                p = astar(fine, fmaps, fsrc, fdst)
                if p is not None:
                    emit(board, fine, net, p, width, via_d, via_drill)
                    fixed += 1
                    print(f"  {name}: joined an island on the fine grid ({len(p)} cells)")
                CLEAR, RES = keep
                grid = Grid(board, RES)
                if p is not None:
                    continue
            if p is None:
                print(f"  {name}: could not join an island ({len(groups)} islands)")
                break
            emit(board, grid, net, p, width, via_d, via_drill)
            fixed += 1
            print(f"  {name}: joined an island ({len(p)} cells)")
    for z in zones:
        board.Add(z)
    pcbnew.ZONE_FILLER(board).Fill(board.Zones())
    print("repaired connections:", fixed)
    trim_dangling(board)
    board.Save(path_out)


def trim_dangling(board):
    """Delete the stubs DRC calls dangling (left by dropped wires), until there are none."""
    import re
    import tempfile
    for _ in range(8):
        rpt = tempfile.mktemp(suffix=".rpt")
        pcbnew.WriteDRCReport(board, rpt, pcbnew.EDA_UNITS_MILLIMETRES, True)
        text = open(rpt).read()
        hits = re.findall(r"^\[(?:track|via)_dangling\][^\n]*\n(?:[ \t]+(?:Local|Rule)[^\n]*\n)*[ \t]+@\(([-\d.]+) mm, ([-\d.]+) mm\): (Track|Via)", text, re.M)
        if not hits:
            return
        gone = 0
        for xs, ys, kind in hits:
            p = pcbnew.VECTOR2I(nm(float(xs)), nm(float(ys)))
            for t in list(board.GetTracks()):
                if kind == "Via" and t.GetClass() == "PCB_VIA" and (t.GetPosition() - p).EuclideanNorm() < nm(0.01):
                    board.Remove(t); gone += 1
                elif kind == "Track" and t.GetClass() == "PCB_TRACK" and \
                        min((t.GetStart() - p).EuclideanNorm(), (t.GetEnd() - p).EuclideanNorm()) < nm(0.01):
                    board.Remove(t); gone += 1
        print("removed dangling:", gone)
        pcbnew.ZONE_FILLER(board).Fill(board.Zones())


if __name__ == "__main__":
    repair(sys.argv[1], sys.argv[2])
