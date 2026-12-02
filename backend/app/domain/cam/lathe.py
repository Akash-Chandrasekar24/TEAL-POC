"""2-axis turning from the built part's mesh.

Frame: Z along the spindle, Z0 = the part's front face (towards the tailstock), the part at negative Z; X = DIAMETER.
Every move is written out (G0 / G1): the roughing and finishing cycles (G71 / G70) are not used because their block format differs
between controls. The finishing passes carry the tool's nose radius themselves (no G41 / G42): the programmed point is the insert's
imaginary tip, which is what a tool is touched off with on a lathe (outside tool: tip on -X and -Z of the nose; boring bar: +X and -Z).
"""
from __future__ import annotations

import math

import numpy as np

from app.domain.cam import geom

STEP = 0.02          # mm between profile samples along Z


def _section_radii(tri: np.ndarray, ax: int, other: int):
    """Half-section in the plane through the axis that contains axis `other`: at every Z sample the outer radius and the bore radius
    (0 = solid at the centre), from where the material boundary crosses the radial line."""
    v = tri.reshape(-1, 3)
    lo, hi = v.min(0), v.max(0)
    c = (lo + hi) / 2
    third = 3 - ax - other
    a, b = tri[:, :, other] - c[other], tri[:, :, third] - c[third]
    # the radial coordinate is the vertex's true distance from the axis (signed by side): every mesh vertex lies on the real surface,
    # so a crossing interpolated between two vertices is the true radius (exact for cylinders and cones), not a chord of the facets
    t2 = np.stack([tri[:, :, ax] - lo[ax], np.sign(a + 1e-12) * np.hypot(a, b), b], axis=2)
    loops = geom.slice_mesh(t2, 0.0)
    L = float(hi[ax] - lo[ax])
    u = np.clip(np.arange(0, L + 1e-9, STEP), 1e-4, L - 1e-4)
    r_out = np.zeros(len(u))
    r_min = np.full(len(u), np.inf)
    count = np.zeros(len(u), int)
    for lp in loops:
        a, b = lp, np.roll(lp, -1, 0)
        for (pa, pb) in zip(a, b):
            u0, u1 = (pa[0], pb[0]) if pa[0] < pb[0] else (pb[0], pa[0])
            if u1 - u0 < 1e-9:
                continue
            i0, i1 = np.searchsorted(u, u0), np.searchsorted(u, u1)
            if i1 <= i0:
                continue
            w = pa[1] + (u[i0:i1] - pa[0]) / (pb[0] - pa[0]) * (pb[1] - pa[1])
            pos = w > 1e-6
            idx = np.arange(i0, i1)[pos]
            w = w[pos]
            np.maximum.at(r_out, idx, w)
            np.minimum.at(r_min, idx, w)
            np.add.at(count, idx, 1)
    r_in = np.where((count % 2 == 0) & (count > 0), r_min, 0.0)
    return u, r_out, r_in, L


def profile(tri: np.ndarray, ax: int) -> dict | None:
    """The turned profile along axis `ax` (0/1/2), or None. round_fraction: share of the length where two perpendicular half-sections agree."""
    o = [i for i in range(3) if i != ax]
    u, ro1, ri1, L = _section_radii(tri, ax, o[0])
    _, ro2, ri2, _ = _section_radii(tri, ax, o[1])
    if not ro1.any():
        return None
    agree = np.abs(ro1 - ro2) < 0.05                                          # the outside is round (a lathe can make it)
    inner_agree = np.abs(ri1 - ri2) < 0.05
    r_out = np.maximum(ro1, ro2)                                             # the round shape the lathe makes (milling cuts features into it)
    r_in = np.where((ri1 > 0) & (ri2 > 0), np.minimum(ri1, ri2), 0.0)         # the bore a bar can make without cutting material at any angle
    # front = the end where a bore opens (it can be bored from there); otherwise the end with the smaller diameter
    if r_in[-1] > 0 and not r_in[0] > 0:
        front_last = True
    elif r_in[0] > 0 and not r_in[-1] > 0:
        front_last = False
    else:
        front_last = r_out[-1] <= r_out[0]
    if front_last:
        u, r_out, r_in = u[::-1], r_out[::-1], r_in[::-1]
        z = u - L
    else:
        z = -u
    env = np.maximum.accumulate(r_out)                                       # what one outside tool can reach from the front
    bore = 0
    while bore < len(r_in) and r_in[bore] > 0:
        bore += 1
    grooves, back = [], 0
    low = r_out < env - 0.05
    i = 0
    while i < len(low):
        if low[i]:
            j = i
            while j < len(low) and low[j]:
                j += 1
            seg_r = r_out[i:j]
            width = (j - i) * STEP
            depth = float((env[i:j] - seg_r).max())
            flat = float(seg_r.max() - seg_r.min()) < 0.1
            if j >= len(low):                                                  # falls away to the back end: a back chamfer / shoulder,
                back += 1                                                     # made after parting off (part turned round)
                break
            grooves.append({"z_front": round(float(z[i]), 3), "z_back": round(float(z[j - 1]), 3), "width": round(width, 3),
                            "depth": round(depth, 3), "bottom_diameter": round(2 * float(seg_r.min()), 3), "flat_bottom": flat})
            i = j
        else:
            i += 1
    return {"axis": "xyz"[ax], "length": round(float(L), 3), "max_diameter": round(2 * float(r_out.max()), 3),
            "bore_diameter_min": round(2 * float(r_in[:bore].min()), 3) if bore else None, "bore_depth": round(bore * STEP, 3) if bore else 0.0,
            "grooves": grooves[:20], "back_faces": back, "round_fraction": round(float(agree.mean()), 3),
            "not_round": round(1 - float((agree & inner_agree).mean()), 3), "_z": z, "_r_out": r_out, "_r_in": r_in, "_env": env, "_bore_n": bore}


# ------------------------------------------------------------------ toolpaths
def _simplify(pts: np.ndarray, tol: float = 0.002) -> np.ndarray:
    """Douglas-Peucker on (z, r): keeps the profile within tol."""
    keep = np.zeros(len(pts), bool)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        a, b = stack.pop()
        if b <= a + 1:
            continue
        p, q = pts[a], pts[b]
        d = q - p
        L = np.hypot(*d) + 1e-12
        dev = np.abs(d[0] * (pts[a + 1:b, 1] - p[1]) - d[1] * (pts[a + 1:b, 0] - p[0])) / L
        k = int(np.argmax(dev))
        if dev[k] > tol:
            keep[a + 1 + k] = True
            stack += [(a, a + 1 + k), (a + 1 + k, b)]
    return pts[keep]


def _nose_path(z: np.ndarray, r: np.ndarray, rn: float, outside: bool) -> np.ndarray:
    """Imaginary-tip path that keeps a nose of radius rn tangent to the profile r(z): centre = envelope of circles on the profile,
    tip = centre -/+ rn in X and -rn in Z."""
    n = max(1, int(round(rn / STEP)))
    c = r + rn if outside else r - rn
    for k in range(1, n + 1):
        h = math.sqrt(max(rn * rn - (k * STEP) ** 2, 0.0))
        for sh in (k, -k):
            rr = np.roll(r, sh)
            if sh > 0:
                rr[:sh] = r[0]
            else:
                rr[sh:] = r[-1]
            c = np.maximum(c, rr + h) if outside else np.minimum(c, rr - h)
    tip_r = c - rn if outside else c + rn
    return np.c_[z - rn, tip_r]


def plan(tri: np.ndarray, t: dict, c: dict, m: dict, group: str, make_tool, warn: list) -> dict:
    from app.db import cam as db
    tools = {x["id"]: x for x in db.tools()}
    prof = profile(tri, "xyz".index(t["axis"]))
    z, r_out, r_in, env = prof["_z"], prof["_r_out"], prof["_r_in"], prof["_env"]
    L = prof["length"]
    st = {"diameter": 2.0, "face": 1.0, "part_off": 3.0, **{k: float(v) for k, v in (c.get("stock") or {}).items()}}
    allow = min(max(float(c.get("allowance", 0.3)), 0.1), 1.0)
    bar = math.ceil(prof["max_diameter"] + 2 * st["diameter"])
    safe_x, safe_z = bar + 10.0, st["face"] + 5.0
    numbers, ops = {}, []
    ov = c.get("cutting") or {}

    def tool(role):
        tid = (c.get("tools") or {}).get(role)
        if not tid:
            return None
        return make_tool(tools[tid], numbers.setdefault(tid, len(numbers) + 1), group, m, ov.get(tid))

    def turning(tl, rough=True):
        d, ov = tl["data"], tl["override"]
        if ov.get("person"):                                                  # a person's values: used as given
            vc = float(ov.get("vc") or d["vc"])
            f = float(ov.get("fz") or ov.get("feed") or (d["feed_per_d"] if rough else d["feed_min"] + 0.5 * (d["feed_max"] - d["feed_min"])))
            return vc, f, d["ap_per_d"]
        vc = min(max((ov.get("vc") or d["vc"]), 0.5 * d["vc"]), 1.1 * d["vc"])
        f = ov.get("fz") or (d["feed_per_d"] if rough else d["feed_min"] + 0.5 * (d["feed_max"] - d["feed_min"]))
        return vc, min(max(f, d["feed_min"]), d["feed_max"]), d["ap_per_d"]

    def op(kind, title, tl, moves, css=True, vc=0.0, f=0.0, rpm=0.0):
        cap = m["max_rpm"]
        ops.append({"id": len(ops) + 1, "setup": 1, "kind": kind, "title": title, "tool": tl["tool"], "css": css, "vc": round(vc, 1),
                    "rpm": round(rpm or min(1000 * vc / (math.pi * max(bar, 1)), cap)), "rpm_cap": cap, "feed": round(f, 3), "fz": round(f, 3),
                    "moves": moves})
        cyc = next((mv for mv in moves if mv.get("t") == "cycle"), None)       # a drilling cycle on the axis: keep its kind and peck step
        if cyc:
            ops[-1].update({"cycle": cyc["kind"], **({"q": cyc["q"]} if cyc.get("q") else {})})

    rough, finish = tool("rough"), tool("finish")
    vc, f, ap = turning(rough)
    rn = rough["tool"]["corner_radius"] or 0.4
    # face
    mv, zz = [], st["face"]
    while zz > 1e-6:
        zz = max(0.0, zz - ap)
        mv += [{"t": "rapid", "x": bar + 2.0, "z": zz + 1.0}, {"t": "rapid", "z": zz}, {"t": "feed", "x": 0.0, "f": f},
               {"t": "rapid", "z": zz + 1.0}, {"t": "rapid", "x": bar + 2.0}]
    op("face", f"Face the front to Z0 ({st['face']:g} mm)", rough, mv, vc=vc, f=f)
    warn.append(f"Facing to the centre leaves a pip no bigger than the nose radius (R{rn:g}).")
    # centre drill and drill the bore
    bore_n = prof["_bore_n"]
    if bore_n:
        bore_min = prof["bore_diameter_min"]
        depth = prof["bore_depth"]
        through = depth >= L - 0.05
        cd = tool("centre")
        if cd:
            d = cd["data"]
            cf = cd["override"].get("fz") or cd["override"].get("feed") or d["feed_min"]
            rpm = min(cd["override"].get("rpm") or 1000 * (cd["override"].get("vc") or d["vc"]) / (math.pi * cd["tool"]["diameter"]), m["max_rpm"])
            op("centre", "Centre-drill the front", cd, [{"t": "rapid", "x": 0.0, "z": 2.0},
                                                        {"t": "cycle", "kind": "drill", "pts": [[0.0, 0.0]], "z": -3.0, "r": 1.0, "clear": safe_z,
                                                         "f": cf}], css=False, rpm=rpm, f=cf)
        dr = tool("drill")
        if dr:
            D = dr["tool"]["diameter"]
            d = dr["data"]
            fr = dr["override"].get("fz") or dr["override"].get("feed") or min(max(d["feed_per_d"] * D, d["feed_min"]), d["feed_max"])
            rpm = min(dr["override"].get("rpm") or 1000 * (dr["override"].get("vc") or d["vc"]) / (math.pi * D), m["max_rpm"])
            bottom = -(depth + (0.3 * D + 1 if through else 0))
            op("drill", f"{'Peck-drill' if depth > 3 * D else 'Drill'} D{D:g} along the axis, {depth:g} mm deep", dr,
               [{"t": "rapid", "x": 0.0, "z": 2.0}, {"t": "cycle", "kind": "peck" if depth > 3 * D else "drill", "pts": [[0.0, 0.0]], "z": round(bottom, 3),
                                                     "r": 1.0, "q": D, "clear": safe_z, "f": fr}], css=False, rpm=rpm, f=fr)
            if not through:
                warn.append(f"The bore is blind: the drill leaves a {0.3 * D:.1f} mm cone; boring makes the floor flat only if the bar reaches it.")
        bo = tool("bore")
        inner = np.minimum.accumulate(r_in[:bore_n])                          # what a bar entering from the front can reach
        if bo and dr:
            bvc, bf, bap = turning(bo)
            start_r = dr["tool"]["diameter"] / 2
            mv, rho = [], start_r
            while rho < inner.max() - allow - 1e-6:
                rho = min(rho + bap, inner.max() - allow)
                reach = z[:bore_n][inner - allow >= rho - 1e-6]
                if not len(reach):
                    break
                zend = float(reach.min())
                mv += [{"t": "rapid", "x": 2 * (rho - bap) if rho - bap > start_r else 2 * start_r - 0.5, "z": 1.0},
                       {"t": "rapid", "x": 2 * rho}, {"t": "feed", "z": zend, "f": bf}, {"t": "feed", "x": 2 * (rho - 0.5), "f": bf},
                       {"t": "rapid", "z": 1.0}]
            path = _simplify(_nose_path(z[:bore_n], inner, bo["tool"]["corner_radius"] or 0.4, outside=False))
            fin = [{"t": "rapid", "x": 2 * start_r - 0.5, "z": 1.0}, {"t": "rapid", "x": 2 * float(path[0, 1])}]
            fin += [{"t": "feed", "x": 2 * float(p[1]), "z": float(p[0]), "f": bf * 0.6} for p in path]
            fin += [{"t": "feed", "x": 2 * float(path[-1, 1]) - 1.0, "f": bf}, {"t": "rapid", "z": 1.0}]
            op("bore", f"Bore to D{2 * inner.max():.2f}: rough then finish the bore profile", bo, mv + fin, vc=bvc, f=bf)
            if (r_in[:bore_n] > inner + 0.05).any():
                warn.append("The bore widens further in (an internal groove or undercut): a bar from the front cannot reach it.")
        elif bore_min:
            warn.append(f"No boring bar fits the D{bore_min:g} bore (or no drill was chosen): the bore is not finished.")
    # rough the outside: passes down to the reachable envelope + allowance, then a profile pass at the allowance
    mv, rho = [], bar / 2
    target = env + allow
    while rho > target.min() + 1e-6:
        rho = max(rho - ap, target.min())
        cut = z[target <= rho + 1e-6]
        if not len(cut):
            break
        zend = max(float(cut.min()), -L)
        mv += [{"t": "rapid", "x": 2 * (rho + ap) + 1, "z": st["face"] + 1.0}, {"t": "rapid", "x": 2 * rho}, {"t": "feed", "z": zend, "f": f},
               {"t": "feed", "x": 2 * (rho + 0.5), "z": zend + 0.5, "f": f}, {"t": "rapid", "z": st["face"] + 1.0}]
    semi = _simplify(np.c_[z, target], 0.01)
    mv += [{"t": "rapid", "x": 2 * float(semi[0, 1]), "z": st["face"] + 1.0}]
    mv += [{"t": "feed", "x": 2 * float(p[1]), "z": float(p[0]), "f": f} for p in semi]
    mv += [{"t": "feed", "x": bar + 1.0, "f": f}, {"t": "rapid", "z": st["face"] + 1.0}]
    op("rough", f"Rough the outside from the D{bar:g} bar, {allow:g} mm left for finishing", rough, mv, vc=vc, f=f)
    # finish the outside along the true profile, nose radius included
    fvc, ff, _ = turning(finish, rough=False)
    rnf = finish["tool"]["corner_radius"] or 0.4
    path = _simplify(_nose_path(z, env, rnf, outside=True))
    path = path[path[:, 0] >= -L - rnf]
    mv = [{"t": "rapid", "x": 2 * float(path[0, 1]), "z": st["face"] + 1.0}]
    mv += [{"t": "feed", "x": 2 * float(p[1]), "z": float(p[0]), "f": ff} for p in path]
    mv += [{"t": "feed", "x": bar + 1.0, "f": ff}, {"t": "rapid", "z": st["face"] + 1.0}]
    op("finish", f"Finish the outside profile (nose R{rnf:g} included, Ra about {1000 * ff ** 2 / (32 * rnf):.1f} um)", finish, mv, vc=fvc, f=ff)
    # grooves (and anything an outside tool cannot reach from the front) with the grooving tool
    gr = tool("groove")
    W = gr["tool"]["diameter"] if gr else 0
    if prof["grooves"]:
        if not gr:
            warn.append(f"{len(prof['grooves'])} groove(s) / back face(s) need a grooving tool: none was chosen.")
        else:
            gvc, gf, _ = turning(gr)
            mv = []
            for g in prof["grooves"]:
                if g["width"] + 1e-6 < W:
                    warn.append(f"Groove at Z{g['z_front']:g} is {g['width']:g} mm wide: narrower than the {W:g} mm grooving tool.")
                    continue
                positions = np.arange(g["z_front"], g["z_back"] + W - 1e-6, -0.8 * W)
                positions = np.unique(np.r_[positions, g["z_back"] + W])[::-1]
                for zr in positions:                                          # reference: the tool's front (+Z) corner
                    span = (z <= zr + 1e-9) & (z >= zr - W - 1e-9)
                    bottom = float(r_out[span].max()) if span.any() else g["bottom_diameter"] / 2
                    top = float(env[span].max()) if span.any() else bottom
                    mv += [{"t": "rapid", "x": 2 * top + 2, "z": float(zr)}, {"t": "feed", "x": 2 * bottom, "f": gf},
                           {"t": "rapid", "x": 2 * top + 2}]
                if not g["flat_bottom"]:
                    warn.append(f"The recess at Z{g['z_front']:g} has a shaped bottom: plunged in steps of {0.8 * W:.1f} mm, it is left with small ridges.")
            if mv:
                mv.append({"t": "rapid", "x": safe_x})
                op("groove", f"Cut {len(prof['grooves'])} groove(s) with the {W:g} mm grooving tool", gr, mv, vc=gvc, f=gf)
    # part off behind the part
    if gr:
        gvc, gf, _ = turning(gr)
        stop = 2 * float(r_in[-1]) - 1.0 if r_in[-1] > 0 else 0.0
        op("part_off", f"Part off at Z{-L:g}", gr, [{"t": "rapid", "x": bar + 2.0, "z": -L}, {"t": "feed", "x": max(stop, 0.0), "f": gf * 0.7},
                                                   {"t": "rapid", "x": bar + 2.0}], vc=gvc, f=gf * 0.7)
    else:
        warn.append("No grooving tool: the part is not parted off.")
    if prof["back_faces"]:
        warn.append("The back end gets smaller towards the end (a chamfer or shoulder facing the chuck): one outside tool from the front "
                    "cannot cut it; turn the part round after parting off and face / chamfer the back.")
    if prof["not_round"] > 0.02:
        warn.append(f"{100 * prof['not_round']:.0f} % of the length is not round (cross holes, flats, pin bosses): those features need a "
                    "milling setup after turning; the lathe program makes only the round shape they are cut from.")
    return {"setups": [{"id": 1, "offset": m["work_offsets"][0], "title": "chuck the bar",
                        "note": f"Z0 = the part's front face, X in diameter; bar D{bar:g}, {L + st['face'] + st['part_off'] + 20:.0f} mm out of the chuck"}],
            "ops": ops, "safe_z": safe_z, "safe_x": safe_x, "stock_text": f"BAR D{bar:g} X {L + st['face'] + st['part_off']:.1f} MM + GRIP",
            "stock": None}
