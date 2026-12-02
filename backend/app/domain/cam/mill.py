"""3-axis milling from the built part's mesh: what the part needs (analyse) and the toolpaths for a chosen strategy (plan).

Frame of a setup: the chosen direction points up (+Z, the spindle); X0 Y0 = the part's lower-left corner, Z0 = the part's top.
Setup 2 (optional) is the part turned over (about X): it removes the gripping skin and whatever only the underside can reach.

Roughing: level by level (every flat floor of the part, and steps no deeper than ap), tool-centre loops at growing distance from the
part (raster distance map), climb milling. Finishing: every wall loop at the floors, exact lines and arcs offset by the finishing tool's
radius, checked against the true wall (no gouge) and against all material above (no collision). Drilling: through holes that a drill of
the library matches (a thread from the build list: tap drill + tap). Everything else is milled.
"""
from __future__ import annotations

import math

import cv2
import numpy as np

from app.domain.cam import geom

CLEAR = 2.0          # mm above the stock for moves between cuts
SAFE = 25.0          # mm above the stock for tool changes and setups


# ------------------------------------------------------------------ the part in one setup frame
class Frame:
    def __init__(self, tri: np.ndarray, up: str):
        t, _ = geom.rotate_to(tri, up)
        v = t.reshape(-1, 3)
        lo, hi = v.min(0), v.max(0)
        self.tri = t - np.array([lo[0], lo[1], hi[2]])                        # X0 Y0 lower-left, Z0 top of the part
        self.size = hi - lo
        self.H = float(self.size[2])
        v = self.tri.reshape(-1, 3)
        hs = np.unique(np.round(v[:, 2], 3))
        if len(hs) > 500:                                                     # very curved parts: keep every floor, sample the rest
            n = self.tri_normals()
            floors = np.unique(np.round(self.tri[np.abs(n[:, 2]) > 0.9999][:, 0, 2], 3))
            hs = np.unique(np.r_[floors, hs[np.linspace(0, len(hs) - 1, 400).astype(int)]])
        self.heights = hs[::-1]                                               # top down

    def tri_normals(self) -> np.ndarray:
        n = np.cross(self.tri[:, 1] - self.tri[:, 0], self.tri[:, 2] - self.tri[:, 0])
        return n / (np.linalg.norm(n, axis=1, keepdims=True) + 1e-12)

    def floors(self) -> list[float]:
        """Heights of the flat faces that look up (where a flat end mill stops), top down, without the part's top (Z0)."""
        n = self.tri_normals()
        up = self.tri[n[:, 2] > 0.9999]
        zs = sorted({round(float(z), 3) for z in up[:, 0, 2]}, reverse=True)
        return [z for z in zs if z < -1e-3]

    def sloped_area(self) -> float:
        """Area of faces neither flat nor vertical (need a ball end mill: not finished by this plan)."""
        n = self.tri_normals()
        a = 0.5 * np.linalg.norm(np.cross(self.tri[:, 1] - self.tri[:, 0], self.tri[:, 2] - self.tri[:, 0]), axis=1)
        mid = (np.abs(n[:, 2]) < 0.9999) & (np.abs(n[:, 2]) > 0.02)
        return float(a[mid].sum())


_FRAMES: list = []         # (mesh, up, Frame): one frame per mesh and direction, its sections and analysis computed once


def frame(tri: np.ndarray, up: str) -> "Frame":
    for m, u, fr in _FRAMES:
        if m is tri and u == up:
            return fr
    fr = Frame(tri, up)
    _FRAMES.insert(0, (tri, up, fr))
    del _FRAMES[12:]
    return fr


def _sections(fr: Frame):
    """Section loops just below every distinct height (what lies under each level), top down. Computed once per frame."""
    if getattr(fr, "_secs", None) is None:
        out = []
        for h in fr.heights:
            z = float(h) - 1e-3
            if z <= -fr.H:
                continue
            out.append((z, geom.slice_mesh(fr.tri, z)))
        fr._secs = out
    return fr._secs


def holes(fr: Frame, sections) -> list[dict]:
    """Round holes seen from above: centre, diameter, entry height, bottom height, through or blind."""
    found = {}
    for z, loops in sections:
        for lp in loops:
            if geom.area(lp) >= 0:                                            # holes run clockwise (material on the left)
                continue
            fc = geom.full_circle(geom.fit(lp))
            if not fc:
                continue
            key = (round(fc[0][0], 2), round(fc[0][1], 2), round(2 * fc[1], 2))
            h = found.setdefault(key, {"x": float(fc[0][0]), "y": float(fc[0][1]), "d": round(2 * fc[1], 3), "top": z, "bottom": z})
            h["top"], h["bottom"] = max(h["top"], z), min(h["bottom"], z)
    out = []
    for i, h in enumerate(sorted(found.values(), key=lambda h: (-h["d"], h["x"], h["y"]))):
        top = min(0.0, round(h["top"] + 1e-3, 3))
        above = [float(x) for x in fr.heights if x > h["top"] + 2e-3]
        top = round(min(above), 3) if above else 0.0
        through = h["bottom"] < -fr.H + 0.01
        out.append({"key": f"h{i + 1}", "x": round(h["x"], 3), "y": round(h["y"], 3), "d": h["d"], "entry": top,
                    "bottom": -fr.H if through else round(h["bottom"] - 1e-3, 3), "through": through})
    return out


def analyse(tri: np.ndarray, up: str) -> dict:
    """What a person (or the AI) needs to choose tools for this setup direction: size, floors, walls, inside corners, holes, slopes."""
    fr = frame(tri, up)
    if getattr(fr, "_analysis", None) is not None:
        return {**fr._analysis, "holes": [dict(h) for h in fr._analysis["holes"]]}
    secs = _sections(fr)
    radii, walls = [], 0
    for z in [f + 1e-3 for f in fr.floors()] + [-fr.H + 1e-3]:
        for lp in geom.slice_mesh(fr.tri, z):
            pr = geom.fit(lp)
            if geom.full_circle(pr):
                continue
            walls += 1
            radii += geom.concave_radii(pr)
    sharp = sum(1 for r in radii if r < 0.05)
    real = sorted(r for r in radii if r >= 0.05)
    fr._analysis = {"up": up, "size": [round(float(x), 3) for x in fr.size], "depth": round(fr.H, 3), "floors": fr.floors()[:30],
            "inside_corner_min_radius": round(real[0], 3) if real else None, "sharp_inside_corners": sharp, "wall_loops": walls,
            "holes": holes(fr, secs), "sloped_area_mm2": round(fr.sloped_area(), 1)}
    return analyse(tri, up)


# ------------------------------------------------------------------ cutting values
def cutting_values(tool: dict, data: dict, machine: dict, ae: float | None = None, override: dict | None = None) -> dict:
    """rpm = 1000 Vc / (pi D) capped to the machine; feed = rpm * z * fz (chip thinning when ae < D/2, at most x1.6); plunge 40 %."""
    D = tool["diameter"] or 1
    ov = override or {}
    kind = tool["type"]
    teeth = tool["flutes"] if kind in ("end_mill", "face_mill") else 1
    if ov.get("rpm") or ov.get("feed"):                                       # a person's values: used as given, inside the machine's limits
        rpm = min(max(float(ov.get("rpm") or 1000 * data["vc"] / (math.pi * D)), machine["min_rpm"]), machine["max_rpm"])
        fz0 = tool["pitch"] if kind == "tap" else min(max(data["feed_per_d"] * D, data["feed_min"]), data["feed_max"])
        feed = min(float(ov.get("feed") or rpm * teeth * fz0), machine["max_feed"])
        if kind == "tap":
            feed = rpm * tool["pitch"]
        return {"rpm": round(rpm), "vc_used": round(rpm * math.pi * D / 1000, 1), "fz": round(feed / (rpm * teeth), 4), "feed": round(feed, 1),
                "plunge": round(feed * 0.4, 1), "ap": data.get("ap_per_d", 0) * D, "ae": data.get("ae_per_d", 0) * D}
    vc = ov.get("vc") or data["vc"]
    if kind == "tap":
        fz = tool["pitch"]
    else:
        fz = (override or {}).get("fz") or min(max(data["feed_per_d"] * D, data["feed_min"]), data["feed_max"])
    rpm = 1000 * vc / (math.pi * D)
    rpm = min(max(rpm, machine["min_rpm"]), machine["max_rpm"])
    thin = 1.0
    if ae and kind == "end_mill" and ae < D / 2:
        thin = min(1 / math.sqrt(1 - (1 - 2 * ae / D) ** 2), 1.6)
    feed = min(rpm * teeth * fz * thin, machine["max_feed"])
    return {"rpm": round(rpm), "vc_used": round(rpm * math.pi * D / 1000, 1), "fz": round(fz, 4), "feed": round(feed, 1),
            "plunge": round(min(feed * 0.4, machine["max_feed"]), 1), "ap": data.get("ap_per_d", 0) * D, "ae": data.get("ae_per_d", 0) * D}


# ------------------------------------------------------------------ toolpath helpers
def _orient(loop: np.ndarray, grid: geom.Grid, dist: np.ndarray) -> np.ndarray:
    """Climb milling (spindle M3): the part's material on the RIGHT of travel."""
    d = np.roll(loop, -1, 0) - loop
    nrm = np.c_[-d[:, 1], d[:, 0]] / (np.linalg.norm(d, axis=1, keepdims=True) + 1e-9)
    left = grid.at(dist, loop + 0.5 * nrm)
    right = grid.at(dist, loop - 0.5 * nrm)
    return loop[::-1] if np.mean(left < right) > 0.5 else loop


def _loop_moves(loop: np.ndarray, z: float, z_from: float, f: float, plunge: float, tol: float) -> list[dict]:
    """One closed roughing loop at height z: in at its start, round it as lines and arcs within tol of the loop (a straight move per
    raster point made a 65 000-line program; within a third of the allowance it stays clear of every wall), back to the start."""
    path = geom.fit(loop, tol)
    p0 = path[0][1]
    mv = [{"t": "rapid", "z": CLEAR + max(z_from, 0)}, {"t": "rapid", "x": float(p0[0]), "y": float(p0[1])},
          {"t": "rapid", "z": z_from + 1.0}, {"t": "feed", "z": z, "f": plunge}]
    return mv + _prim_moves(path, f)


def _prim_moves(path, f) -> list[dict]:
    mv = []
    for pr in path:
        if pr[0] == "L":
            mv.append({"t": "feed", "x": float(pr[2][0]), "y": float(pr[2][1]), "f": f})
        else:
            mv.append({"t": "arc", "cw": not pr[4], "x": float(pr[2][0]), "y": float(pr[2][1]), "cx": float(pr[3][0]), "cy": float(pr[3][1]), "f": f})
    return mv


def _reverse(path):
    return [("L", p[2], p[1]) if p[0] == "L" else ("A", p[2], p[1], p[3], not p[4]) for p in reversed(path)]


# ------------------------------------------------------------------ the plan of one setup
def plan_setup(fr: Frame, s: dict, ctx: dict, warn: list, remaining=None) -> tuple[list[dict], dict]:
    """Operations of one setup. ctx: tools, cutting values, stock, allowance, hole decisions. remaining(z, grid) -> mask of the
    material still there before this setup (None = the full stock block)."""
    st = ctx["stock"]
    res = float(np.clip(max(fr.size[0], fr.size[1]) / 1600, 0.05, 0.25))
    margin = max(ctx["rough"]["tool"]["diameter"], 10) + st["side"] + 5
    grid = geom.Grid((-margin, -margin), (fr.size[0] + margin, fr.size[1] + margin), res)
    block = grid.mask([np.array([[-st["side"], -st["side"]], [fr.size[0] + st["side"], -st["side"]],
                                 [fr.size[0] + st["side"], fr.size[1] + st["side"]], [-st["side"], fr.size[1] + st["side"]]])])
    secs = _sections(fr)
    top = st["top"] if s["id"] == 1 else st["bottom"]                         # stock above Z0 in this setup
    ops = []

    # facing
    if top > 1e-3:
        t = ctx["face"]
        cv = t["cv"]
        D = t["tool"]["diameter"]
        mv, z, step = [], top, max(cv["ap"], 0.2) if cv["ap"] else 1.0
        x0, x1 = -st["side"] - D / 2 - 2, fr.size[0] + st["side"] + D / 2 + 2
        ys = np.arange(-st["side"] + 0.35 * D, fr.size[1] + st["side"] + 0.35 * D, 0.7 * D)
        while z > 1e-6:
            z = max(0.0, z - step)
            mv += [{"t": "rapid", "z": top + CLEAR}, {"t": "rapid", "x": x0, "y": float(ys[0])}, {"t": "rapid", "z": z}]
            for i, y in enumerate(ys):
                xa, xb = (x0, x1) if i % 2 == 0 else (x1, x0)
                if i:
                    mv.append({"t": "feed", "y": float(y), "f": cv["feed"]})
                mv.append({"t": "feed", "x": xb, "f": cv["feed"]})
        ops.append({"kind": "face", "title": f"Face the top to Z0 ({top:.2f} mm of stock)", "tool": t["tool"], **_speeds(cv), "moves": mv})

    # levels: every floor, and steps no deeper than ap
    rough = ctx["rough"]
    rcv = rough["cv"]
    ap = max(min(rcv["ap"], rough["tool"]["flute_length"] * 0.8), 0.5)
    stops = sorted(set([round(f, 3) for f in fr.floors()] + [round(-fr.H, 3)]), reverse=True)
    levels, prev = [], 0.0
    for f in stops:
        k = max(1, math.ceil((prev - f) / ap - 1e-9))
        levels += [prev - (prev - f) * (i + 1) / k for i in range(k)]
        prev = f
    drilled = [h for h in ctx["holes"] if h["action"] in ("drill", "tap") and h["setup"] == s["id"]]

    heights = np.array([h for h, _ in secs])
    packed = np.stack([np.packbits(grid.mask(loops)) for _, loops in secs]) if secs else None   # each section rasterised once
    shadow = {}

    def keep_at(z, holes=True):
        """Material the tool must not touch at level z: every section above z, plus drilled holes (they are drilled, not milled)."""
        key = round(z, 5)
        if key not in shadow:
            sel = heights > z + 1e-6
            bits = np.bitwise_or.reduce(packed[sel], axis=0) if packed is not None and sel.any() else None
            shadow[key] = (np.unpackbits(bits)[:grid.h * grid.w].reshape(grid.h, grid.w) if bits is not None
                           else np.zeros((grid.h, grid.w), np.uint8))
        m = shadow[key].copy()
        for h in drilled if holes else []:
            if h["entry"] >= z - 1e-6:
                m |= grid.disk(h["x"], h["y"], h["d"] / 2 + 0.02)
        return m

    allow = ctx["allowance"]
    r = rough["tool"]["diameter"] / 2
    so = max(min(rcv["ae"] or 0.4 * 2 * r, 0.9 * 2 * r), 0.1)
    rmoves, z_prev = [], 0.0
    cache = {}
    for z in levels:
        keep = keep_at(z)
        cache[round(z, 3)] = keep
        there = block if remaining is None else remaining(z, grid)
        clear = there & (1 - keep)
        if clear.sum() * res * res < 0.5:
            z_prev = z
            continue
        dist = grid.distance(keep)
        dclear = grid.distance(clear)
        top_d = float(dist[clear > 0].max())
        lv = r + allow
        loops = []
        while lv <= top_d + r:
            for lp in grid.iso_loops(dist, lv, tol=allow / 3):
                if len(lp) >= 3 and float(grid.at(dclear, lp).min()) < r:      # the tool touches material still to remove
                    loops.append((lv, _orient(lp, grid, dist)))
            lv += so
        for _, lp in sorted(loops, key=lambda x: -x[0]):
            rmoves += _loop_moves(lp, z, z_prev, rcv["feed"], rcv["plunge"], min(0.1, allow / 3))
        z_prev = z
    if rmoves:
        ops.append({"kind": "rough", "title": f"Rough every level to {allow:.2f} mm from the walls ({len(levels)} levels, step <= {ap:.1f} mm)",
                    "tool": rough["tool"], **_speeds(rcv), "moves": rmoves + [{"t": "rapid", "z": top + CLEAR}]})

    # finishing walls: exact lines and arcs, band by band
    fin = ctx["finish"]
    rf = fin["tool"]["diameter"] / 2
    fcv = fin["cv"]
    fmoves, skipped, band_top, coarse = [], 0, 0.0, 0.0
    for z in stops:
        loops = geom.slice_mesh(fr.tri, z + 1e-3)
        keep = cache.get(round(z, 3))
        if keep is None:
            keep = keep_at(z)
        dist = grid.distance(keep)
        there = block if remaining is None else remaining(z, grid)
        for lp in loops:
            pr = geom.fit(lp)
            fc = geom.full_circle(pr)
            if fc and any(abs(h["x"] - fc[0][0]) < 0.02 and abs(h["y"] - fc[0][1]) < 0.02 and abs(h["d"] - 2 * fc[1]) < 0.02 for h in drilled):
                continue
            path = geom.offset(pr, rf)
            paths, tol = [], 0.005
            if path is not None and geom.distance_to(geom.sample(path, 0.1), pr).min() >= rf - tol:
                paths = [path]
            else:                                                             # narrow spots: fine raster, exact to about one cell
                lps, cell = geom.raster_offset(pr, rf)
                tol = 1.5 * cell
                paths = [geom.fit(lp, min(0.01, cell / 4)) for lp in lps]
                coarse = max(coarse, cell)
            if not paths:
                skipped += 1
                continue
            for path in paths:
                pts = geom.sample(path, 0.1)
                if geom.distance_to(pts, pr).min() < rf - tol or grid.at(dist, pts).min() < rf - 1.5 * res:
                    skipped += 1                                              # would gouge this wall or touch material above
                    continue
                if not (grid.at(there, pts) > 0).any() and not (grid.at(grid.distance(there), pts) < rf + allow + 0.5).any():
                    continue                                                  # nothing left there to finish in this setup
                fmoves += _finish_moves(path, pr, rf, z, band_top, fin, fcv, grid, dist, allow)
        band_top = z
    if coarse:
        warn.append(f"Setup {s['id']}: some walls have spots narrower than the finishing tool allows for an exact contour; those are finished as "
                    f"short straight lines, accurate to about {coarse:.2f} mm.")
    if skipped:
        warn.append(f"Setup {s['id']}: {skipped} wall loop(s) are not finished: the finishing tool (D{2 * rf:g}) does not fit them, or material "
                    "above is in the way. They keep the roughing allowance; finish them with a smaller tool or another setup.")
    if fmoves:
        ops.append({"kind": "finish", "title": f"Finish the walls (exact contour, D{2 * rf:g} tool)", "tool": fin["tool"], **_speeds(fcv),
                    "moves": fmoves + [{"t": "rapid", "z": top + CLEAR}]})
    return ops + _hole_ops(drilled, ctx, top, warn), {"grid": grid, "keep_at": keep_at, "levels": levels}


def _finish_moves(path, pr, rf, z, band_top, fin, fcv, grid, dist, allow) -> list[dict]:
    """One wall loop, climb milling, from the band's top to its floor in passes no deeper than 90 % of the flutes; lead in and out
    along the wall's outward normal when that spot is clear."""
    s0 = path[0][1]
    t = geom._tangent(path[0], False)
    left = s0 + np.array([-t[1], t[0]]) * min(0.5, rf / 2)
    if geom.distance_to(left[None], pr)[0] > rf:                              # material must be on the left before reversing
        path = _reverse(path)
    path = _reverse(path)                                                    # climb milling: material on the right
    start = path[0][1]
    t = geom._tangent(path[0], False)
    out = np.array([-t[1], t[0]])                                             # away from the material (left of travel after reversing)
    approach = start + out * max(rf, 1.0)
    if grid.at(dist, approach[None])[0] < rf + allow + 0.1:
        approach = start
    depth = min(fin["tool"]["flute_length"] * 0.9, band_top - z)
    n = max(1, math.ceil((band_top - z) / depth - 1e-9))
    mv = []
    for i in range(n):
        zz = band_top - (band_top - z) * (i + 1) / n
        mv += [{"t": "rapid", "z": CLEAR + max(band_top, 0)}, {"t": "rapid", "x": float(approach[0]), "y": float(approach[1])},
               {"t": "rapid", "z": band_top + 1.0}, {"t": "feed", "z": zz, "f": fcv["plunge"]},
               {"t": "feed", "x": float(start[0]), "y": float(start[1]), "f": fcv["feed"]}]
        mv += _prim_moves(path, fcv["feed"])
        mv.append({"t": "feed", "x": float(approach[0]), "y": float(approach[1]), "f": fcv["feed"]})
    return mv


def _hole_ops(drilled, ctx, top, warn) -> list[dict]:
    """Spot every drilled hole, drill (peck when deeper than 3 x D), then tap the threaded ones."""
    ops = []
    if not drilled:
        return ops
    sp = ctx.get("spot")
    if sp:
        ops.append({"kind": "spot", "title": f"Spot-drill {len(drilled)} hole(s), 90 deg", "tool": sp["tool"], **_speeds(sp["cv"]), "cycle": "spot",
                    "holes": [_hole(h, h["entry"] - h["bottom"]) for h in drilled],
                    "moves": [{"t": "cycle", "kind": "spot", "pts": [[h["x"], h["y"]]],
                               "z": round(h["entry"] - min(h["drill"]["tool"]["diameter"] / 2 + 0.1, sp["tool"]["diameter"] / 2 - 0.2), 3),
                               "r": h["entry"] + 2, "clear": top + CLEAR, "f": sp["cv"]["feed"]} for h in drilled]})
    for h in drilled:
        dr = h["drill"]
        D = dr["tool"]["diameter"]
        bottom = (h["bottom"] - 0.3 * D - 1.0) if h["through"] else h["bottom"]
        peck = (h["entry"] - bottom) > 3 * D
        ops.append({"kind": "drill", "title": f"{'Peck-drill' if peck else 'Drill'} D{D:g} at X{h['x']:.2f} Y{h['y']:.2f}"
                    + (" (tap drill)" if h["action"] == "tap" else ""), "tool": dr["tool"], **_speeds(dr["cv"]),
                    "cycle": "peck" if peck else "drill", "q": D, "hole": _hole(h, h["entry"] - bottom),
                    "moves": [{"t": "cycle", "kind": "peck" if peck else "drill", "pts": [[h["x"], h["y"]]], "z": round(bottom, 3),
                               "r": h["entry"] + 2, "q": D, "clear": top + CLEAR, "f": dr["cv"]["feed"]}]})
        if not h["through"]:
            warn.append(f"Hole {h['key']} (D{h['d']:g}) is blind: the drill leaves a {0.3 * D:.1f} mm cone at the bottom.")
    for h in drilled:
        if h["action"] != "tap":
            continue
        tp = h["tap"]
        p = tp["tool"]["pitch"]
        bottom = (h["bottom"] - 1.5 * p) if h["through"] else h["bottom"] + 2 * p
        ops.append({"kind": "tap", "title": f"Tap {tp['tool']['name']} at X{h['x']:.2f} Y{h['y']:.2f}", "tool": tp["tool"], **_speeds(tp["cv"]),
                    "cycle": "tap", "pitch": p, "hole": _hole(h, h["entry"] - bottom),
                    "moves": [{"t": "cycle", "kind": "tap", "pts": [[h["x"], h["y"]]], "z": round(bottom, 3), "r": h["entry"] + 3,
                               "clear": top + CLEAR, "pitch": p, "f": tp["cv"]["feed"]}]})
    return ops


def _hole(h: dict, depth: float) -> dict:
    """The hole an operation makes, as the model has it (diameter, where, how deep, through or blind): what another CAM tool needs to find it."""
    return {"d": round(float(h["d"]), 3), "x": round(float(h["x"]), 3), "y": round(float(h["y"]), 3), "depth": round(float(depth), 3),
            "through": bool(h["through"])}


def _speeds(cv: dict) -> dict:
    return {"rpm": cv["rpm"], "feed": cv["feed"], "vc": cv["vc_used"], "fz": cv["fz"]}
