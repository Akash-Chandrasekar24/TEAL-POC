"""Read a G-code program (as generated, or as a person edited it) against one machine record: checks + a backplot for the preview.

Modal model after RS274/NGC (NISTIR 6556): motion G0/G1/G2/G3/G80-G89, plane G17-G19, units G20/G21, distance G90/G91, length
compensation G43/G49, cutter compensation G40/G41/G42, work offsets G54-G59. Words on one block act in the standard order (feed, speed,
tool, spindle, coolant, ..., motion). The check never changes the program: it reports, the person decides.
"""
from __future__ import annotations

import math
import re

WORD = re.compile(r"([A-Z])\s*([-+]?(?:\d+\.?\d*|\.\d+))")
G_KNOWN = {0, 1, 2, 3, 4, 17, 18, 19, 20, 21, 28, 40, 41, 42, 43, 49, 50, 53, 54, 55, 56, 57, 58, 59, 80, 81, 82, 83, 84, 85, 86, 89, 90, 91,
           94, 95, 96, 97, 98, 99}
M_KNOWN = {0, 1, 2, 3, 4, 5, 6, 8, 9, 30}
CYCLES = {81, 82, 83, 84, 85, 86, 89}


def strip(line: str) -> tuple[str, str]:
    """Code and comment of one line (parenthesised or after ';')."""
    comments = re.findall(r"\(([^)]*)\)", line)
    code = re.sub(r"\([^)]*\)", " ", line)
    if ";" in code:
        code, rest = code.split(";", 1)
        comments.append(rest)
    return code.upper().strip(), " ".join(c.strip() for c in comments)


def read(code: str, m: dict, plan: dict | None = None, segments: bool = False) -> dict:
    """Checks and backplot of a program for machine m. plan (optional): the stock and safe levels the program was made for."""
    lathe = m.get("kind") == "lathe"
    issues, segs = [], []

    def flag(level, n, text):
        if len(issues) < 300:
            issues.append({"level": level, "line": n, "text": text})

    st = {"motion": None, "abs": True, "units": 21, "plane": 18 if lathe else 17, "feed": None, "rpm": None, "spindle": False, "tool": None,
          "pending_tool": None, "len_comp": False, "cutter_comp": False, "per_rev": False, "css": False, "cycle_z": None, "cycle_r": None,
          "cycle_q": None, "retract_initial": True, "wcs": 54}
    pos = {"x": None, "y": None, "z": None}
    end_seen = False

    def mm_min(dia):
        """The feed in mm/min now (per-rev feeds at the spindle speed this diameter gives under constant surface speed)."""
        f = st["feed"] or 0.0
        if not st["per_rev"]:
            return f
        if st["css"]:
            rpm = min(st.get("css_limit") or m["max_rpm"], m["max_rpm"], 1000 * st.get("vc", 0) / (math.pi * max(abs(dia or 0), 1.0)))
        else:
            rpm = st["rpm"] or 0.0
        return f * rpm
    tool_changed_at = None
    extra = {c for c in m.get("extra_codes", [])}
    lines = code.splitlines()
    for n, raw in enumerate(lines, 1):
        text, note = strip(raw)
        if not text or text.startswith("%"):
            continue
        if re.fullmatch(r"O\d+", text.split()[0]) and len(text.split()) == 1:
            continue
        rest = WORD.sub(" ", text)
        if rest.strip() and not re.fullmatch(r"[\sN\d]*", rest):
            flag("error", n, f"cannot read '{rest.strip()[:30]}': every word is a letter followed by a number")
        words = WORD.findall(text)
        gs = [float(v) for k, v in words if k == "G"]
        ms = [float(v) for k, v in words if k == "M"]
        val = {}
        for k, v in words:
            if k not in "GMN":
                if k in val:
                    flag("error", n, f"the word {k} appears twice on one line")
                val[k] = v
        for g in gs:
            code_ok = g in G_KNOWN or f"G{g:g}" in extra
            if not code_ok:
                flag("warning", n, f"G{g:g} is not in this machine's list of codes: check it in the controller manual")
        for mc in ms:
            if not (mc in M_KNOWN or f"M{mc:g}" in extra):
                flag("warning", n, f"M{mc:g} is not in this machine's list of codes: check it in the controller manual")
        for k in "XYZIJKRUW":
            if k in val and "." not in val[k] and float(val[k]) != 0:
                flag("warning", n, f"{k}{val[k]} has no decimal point: many controls read it in the smallest unit (e.g. 0.00{val[k]} mm)")
        # --- modal state (standard order: feed, speed, tool, spindle, coolant, units, plane, compensation, distance, motion)
        if "F" in val:
            st["feed"] = float(val["F"])
        if "S" in val:
            s = float(val["S"])
            if 96 in gs:
                st["css"] = True
                st["vc"] = s
                if not st.get("css_limit"):
                    flag("warning", n, "constant surface speed (G96) with no spindle limit set before it: near the centre the spindle runs "
                                       "up to the machine's maximum")
            elif 50 in gs:
                st["css_limit"] = s
                if s > m["max_rpm"]:
                    flag("error", n, f"spindle limit S{s:g} is above this machine's maximum {m['max_rpm']:g} rpm")
            else:
                st["rpm"] = s
                if 97 in gs:
                    st["css"] = False
                if s > m["max_rpm"] + 1e-6:
                    flag("error", n, f"S{s:g} is above this machine's maximum spindle speed ({m['max_rpm']:g} rpm)")
                elif 0 < s < m.get("min_rpm", 0):
                    flag("warning", n, f"S{s:g} is below this machine's minimum spindle speed ({m['min_rpm']:g} rpm)")
        if "T" in val:
            tnum = int(float(val["T"])) // (100 if lathe and len(val["T"].split(".")[0]) > 2 else 1)
            st["pending_tool"] = tnum
            if lathe or m.get("tool_change") == "manual":
                st["tool"] = tnum
                tool_changed_at = n
            if m.get("tool_slots") and tnum > m["tool_slots"] and m.get("tool_change") == "auto":
                flag("error", n, f"T{tnum}: this machine has only {m['tool_slots']} tool positions")
        if m.get("tool_change") == "manual" and (0.0 in ms or 1.0 in ms):     # a hand tool change: the stop's message names the tool
            hit = re.search(r"\bT(\d+)\b", note.upper())
            if hit:
                st["tool"] = int(hit.group(1))
                st["len_comp"] = False
                tool_changed_at = n
        if 6.0 in ms:
            st["tool"] = st["pending_tool"]
            st["len_comp"] = False
            tool_changed_at = n
            if st["cutter_comp"]:
                flag("error", n, "tool change while cutter compensation (G41/G42) is on: cancel it with G40 first")
        if 3.0 in ms or 4.0 in ms:
            st["spindle"] = True
        if 5.0 in ms:
            st["spindle"] = False
        if 30.0 in ms or 2.0 in ms:
            end_seen = True
            if st["cutter_comp"]:
                flag("error", n, "program ends with cutter compensation still on: add G40")
        for g in gs:
            if g == 20:
                flag("error", n, "G20 (inch) - this program and machine record are in millimetres")
                st["units"] = 20
            elif g == 21:
                st["units"] = 21
            elif g in (17, 18, 19):
                st["plane"] = int(g)
            elif g == 40:
                st["cutter_comp"] = False
            elif g in (41, 42):
                st["cutter_comp"] = True
                if "D" not in val:
                    flag("warning", n, "G41/G42 without a D word: the controller uses the last D")
            elif g == 43:
                st["len_comp"] = True
                if "H" in val and st["tool"] is not None and int(float(val["H"])) != st["tool"]:
                    flag("warning", n, f"H{val['H']} is not the loaded tool's number (T{st['tool']}): check the length offset")
            elif g == 49:
                st["len_comp"] = False
            elif g == 90:
                st["abs"] = True
            elif g == 91:
                st["abs"] = False
            elif 54 <= g <= 59:
                st["wcs"] = int(g)
            elif g in (94, 95):
                st["per_rev"] = g == 95
            elif g == 98:
                st["retract_initial"] = True if not lathe else st["retract_initial"]
            elif g == 99:
                st["retract_initial"] = False if not lathe else st["retract_initial"]
        motion_g = [g for g in gs if g in (0, 1, 2, 3, 80) or g in CYCLES]
        if motion_g:
            st["motion"] = int(motion_g[-1])
            if st["motion"] in CYCLES and not m.get("canned_cycles"):
                flag("error", n, f"G{st['motion']} is a canned cycle and this machine record says it has none")
        if 28 in gs or 53 in gs:                                              # home / machine coordinates: position unknown in work coordinates
            pos = {"x": None, "y": None, "z": None}
            continue
        if 4 in gs:
            continue
        has_axis = any(k in val for k in ("X", "Y", "Z"))
        if not has_axis or st["motion"] in (None, 80):
            continue
        tgt = dict(pos)
        for a in ("x", "y", "z"):
            if a.upper() in val:
                v = float(val[a.upper()])
                tgt[a] = v if st["abs"] or pos[a] is None else pos[a] + v
        mo = st["motion"]
        cutting = mo in (1, 2, 3) or mo in CYCLES
        if cutting:
            if st["tool"] is None:
                flag("error", n, "cutting before any tool is loaded")
            if not st["spindle"]:
                flag("error", n, "cutting move with the spindle stopped")
            if not st["feed"]:
                flag("error", n, "cutting move without a feed rate (F)")
            elif not st["per_rev"] and st["feed"] > m["max_feed"] + 1e-6:
                flag("error", n, f"F{st['feed']:g} is above this machine's maximum feed ({m['max_feed']:g} mm/min)")
            if not lathe and m.get("tool_length_comp") and not st["len_comp"]:
                flag("error", n, "cutting without tool-length compensation (G43 H) after the tool change")
        pts = []
        if mo in (2, 3):
            if None in (pos["x"], pos[("z" if lathe else "y")]):
                flag("error", n, "arc from an unknown position")
            else:
                pts = _arc(pos, tgt, val, mo == 2, lathe, n, flag)
        elif mo in CYCLES:
            if not lathe:
                st["cycle_z"] = float(val["Z"]) if "Z" in val else st["cycle_z"]
                st["cycle_r"] = float(val["R"]) if "R" in val else st["cycle_r"]
                if st["cycle_z"] is None or st["cycle_r"] is None:
                    flag("error", n, "drilling cycle without Z (bottom) or R (start level)")
                elif st["cycle_z"] >= st["cycle_r"]:
                    flag("error", n, "drilling cycle bottom Z is not below its R level")
                else:
                    top = pos["z"] if pos["z"] is not None else st["cycle_r"]
                    x, y = tgt["x"], tgt["y"]
                    if pos["x"] is not None:
                        segs.append([pos["x"], pos["y"], top, x, y, top, 0, n, st["wcs"], 0.0, st["tool"]])
                    segs.append([x, y, top, x, y, st["cycle_r"], 0, n, st["wcs"], 0.0, st["tool"]])
                    segs.append([x, y, st["cycle_r"], x, y, st["cycle_z"], 1, n, st["wcs"], mm_min(0), st["tool"]])
                    segs.append([x, y, st["cycle_z"], x, y, top if st["retract_initial"] else st["cycle_r"], 0, n, st["wcs"], 0.0, st["tool"]])
                    pos = {"x": x, "y": y, "z": top if st["retract_initial"] else st["cycle_r"]}
                    continue
        if not pts:
            pts = [tgt]
        prev = pos
        for q in pts:
            if None not in prev.values() or (lathe and prev["x"] is not None and prev["z"] is not None):
                segs.append([prev["x"], prev.get("y") or 0, prev["z"], q["x"], q.get("y") or 0, q["z"], 0 if mo == 0 else 1, n, st["wcs"],
                             0.0 if mo == 0 else mm_min(q["x"]), st["tool"]])
            prev = q
        pos = tgt
    if not end_seen:
        flag("error", len(lines), "no program end (M30 or M02)")
    _envelope(segs, m, plan, flag, lathe)
    if not lathe:
        _reach(segs, plan, flag)
        _grip(segs, m, plan, flag)
    minutes = 0.0                                                              # cutting and rapid moves (tool changes not counted)
    for sg in segs:
        length = math.dist(sg[0:3], sg[3:6])
        minutes += length / (sg[9] if sg[6] and sg[9] > 0 else m.get("rapid") or 10000)
    out = {"issues": sorted(issues, key=lambda i: (i["level"] != "error", i["line"])), "minutes": round(minutes, 1),
            "errors": sum(i["level"] == "error" for i in issues), "warnings": sum(i["level"] == "warning" for i in issues)}
    if segments:
        out["segments"] = segs
    return out


HOLDER_MM = 20.0       # tool length inside the holder (the same allowance the tool choice uses)
GRIP_MM = 5.0          # height of stock the vise jaws hold, unless the machine record gives grip_mm


def _reach(segs, plan, flag):
    """Every tool's deepest cut against its own length: deeper than the flutes, the shank rubs the wall it is cutting beside (or the drill
    cannot clear its chips); deeper than the tool's length out of the holder, the holder hits the part. Z0 = the top of the part."""
    geo = {op.get("number"): op.get("tool_geo") or {} for op in (plan or {}).get("ops", [])}
    deepest = {}
    for sg in segs:
        if sg[6] == 1 and len(sg) > 10 and sg[10] is not None:
            deepest[sg[10]] = min(deepest.get(sg[10], 0.0), sg[2], sg[5])
    for t, z in sorted(deepest.items()):
        g = geo.get(t) or {}
        depth = -z
        line = next(sg[7] for sg in segs if len(sg) > 10 and sg[10] == t and sg[6] == 1 and min(sg[2], sg[5]) <= z + 1e-9)
        if g.get("overall_length") and depth > g["overall_length"] - HOLDER_MM + 1e-6:
            flag("error", line, f"T{t} cuts {depth:.1f} mm deep but only {g['overall_length'] - HOLDER_MM:.0f} mm of it is out of the holder: "
                                f"the holder hits the part (use a longer tool or cut from the other side)")
        elif g.get("flute_length") and depth > g["flute_length"] + 0.01 and g.get("type") not in ("face_mill", "spot_drill", "centre_drill"):
            flag("warning", line, f"T{t} cuts {depth:.1f} mm deep with {g['flute_length']:g} mm of flutes: the shank rubs any wall deeper than "
                                  f"the flutes (a drill cannot clear its chips): check this tool")


def _grip(segs, m, plan, flag):
    """The vise holds the bottom of the stock: a cut outside the part's outline that goes down into that band runs into the jaws.
    Only the first setup's moves are checked (its frame is the plan's stock)."""
    stock = (plan or {}).get("stock")
    setups = (plan or {}).get("setups") or []
    if not stock or not setups:
        return
    grip = float(m.get("grip_mm") or GRIP_MM)
    band = stock["bottom"] + grip
    x_hi, y_hi = stock["x1"] + stock["x0"], stock["y1"] + stock["y0"]            # the part spans 0..size; the stock adds `side` around it
    try:
        first = int(str(setups[0].get("offset") or "G54").upper().lstrip("G"))      # "G54" -> 54, as the reader keeps it
    except ValueError:
        return
    hits = [sg for sg in segs if sg[6] == 1 and sg[8] == first and min(sg[2], sg[5]) < band - 0.01
            and any(c < -0.01 or c > hi + 0.01 for c, hi in ((sg[0], x_hi), (sg[3], x_hi), (sg[1], y_hi), (sg[4], y_hi)))]
    if hits:
        flag("warning", hits[0][7], f"{len(hits)} cut(s) outside the part go below Z{band:.2f}, into the {grip:g} mm of stock the vise jaws hold: "
                                    "raise the part on parallels, leave that band for the turned-over setup, or use soft jaws / a fixture")


def _arc(p0, p1, val, cw, lathe, n, flag):
    a, b = ("z", "x") if lathe else ("x", "y")
    i_key, j_key = ("K", "I") if lathe else ("I", "J")
    sx, sy, ex, ey = p0[a], p0[b], p1[a], p1[b]
    if lathe:                                                                  # X is a diameter: work in radius
        sy, ey = sy / 2, ey / 2
    if "R" in val:
        r = float(val["R"])
        d = math.hypot(ex - sx, ey - sy)
        if d < 1e-9 or abs(r) < d / 2 - 1e-4:
            flag("error", n, f"R{val['R']} is too small for the arc's end points")
            return []
        h = math.sqrt(max(r * r - d * d / 4, 0))
        mx, my = (sx + ex) / 2, (sy + ey) / 2
        ux, uy = (ex - sx) / d, (ey - sy) / d
        side = (1 if cw else -1) * (1 if r > 0 else -1)
        cx, cy = mx + side * h * uy, my - side * h * ux
    else:
        cx, cy = sx + float(val.get(i_key, 0)), sy + float(val.get(j_key, 0))
    r0, r1 = math.hypot(sx - cx, sy - cy), math.hypot(ex - cx, ey - cy)
    if abs(r0 - r1) > 0.002 + 1e-4 * r0:
        flag("error", n, f"arc end is not on the circle (radius {r0:.4f} at the start, {r1:.4f} at the end): the controller will alarm")
    a0, a1 = math.atan2(sy - cy, sx - cx), math.atan2(ey - cy, ex - cx)
    sweep = (a0 - a1) % (2 * math.pi) if cw else (a1 - a0) % (2 * math.pi)
    if sweep < 1e-9:
        sweep = 2 * math.pi
    k = max(2, int(sweep * r0 / 0.5) + 1)
    out = []
    for i in range(1, k + 1):
        t = a0 + (-1 if cw else 1) * sweep * i / k
        q = dict(p1)
        q[a], q[b] = cx + r0 * math.cos(t), cy + r0 * math.sin(t)
        if lathe:
            q[b] *= 2
        other = "y" if lathe else "z"
        if p0.get(other) is not None and p1.get(other) is not None:
            q[other] = p0[other] + (p1[other] - p0[other]) * i / k
        out.append(q)
    return out


def _envelope(segs, m, plan, flag, lathe):
    if not segs:
        return
    import numpy as np
    s = np.array([x[:6] for x in segs], float)
    lines = [x[7] for x in segs]
    lo = np.minimum(s[:, :3], s[:, 3:6]).min(0)
    hi = np.maximum(s[:, :3], s[:, 3:6]).max(0)
    trav = m.get("travel", {})
    if lathe:
        if hi[0] / 2 > trav.get("x", 1e9) / 2:
            flag("error", 0, f"the tool reaches diameter {hi[0]:.1f} mm: beyond this machine's X travel ({trav.get('x')} mm)")
        if hi[2] - lo[2] > trav.get("z", 1e9):
            flag("error", 0, f"the program spans {hi[2] - lo[2]:.1f} mm in Z: beyond this machine's Z travel ({trav.get('z')} mm)")
        cut = s[np.array([x[6] for x in segs]) == 1]
        if len(cut) and min(cut[:, 0].min(), cut[:, 3].min()) < -0.05:
            k = int(np.argmin(np.minimum(cut[:, 0], cut[:, 3])))
            flag("error", [x[7] for x in segs if x[6] == 1][k], "the tool crosses the spindle centre (X below 0)")
        return
    for i, a in enumerate("xyz"):
        if hi[i] - lo[i] > trav.get(a, 1e9) + 1e-6:
            flag("error", 0, f"the program spans {hi[i] - lo[i]:.1f} mm in {a.upper()}: beyond this machine's travel ({trav.get(a)} mm)")
    if not plan:
        return
    stock = plan.get("stock")
    if not stock:
        return
    feed = np.array([x[6] for x in segs]) == 1
    zmin = np.minimum(s[:, 2], s[:, 5])
    below = np.where(feed & (zmin < stock["bottom"] - 0.01))[0]
    if len(below):
        flag("error", lines[below[0]], f"cuts to Z{zmin[below[0]]:.3f}, below the bottom of the stock (Z{stock['bottom']:.3f}): into the vise or table")
    rapid = ~feed
    horiz = np.hypot(s[:, 3] - s[:, 0], s[:, 4] - s[:, 1]) > 0.01
    low = np.maximum(s[:, 2], s[:, 5]) < stock["top"] - 0.01
    inside = (np.maximum(s[:, 0], s[:, 3]) > stock["x0"]) & (np.minimum(s[:, 0], s[:, 3]) < stock["x1"]) & \
             (np.maximum(s[:, 1], s[:, 4]) > stock["y0"]) & (np.minimum(s[:, 1], s[:, 4]) < stock["y1"])
    risky = np.where(rapid & horiz & low & inside)[0]
    if len(risky):
        flag("warning", lines[risky[0]], f"{len(risky)} rapid move(s) sideways below the top of the stock: make sure they run only through "
                                          "material already removed")
