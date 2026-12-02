"""Generic post-processor: a neutral toolpath (operations of moves) -> G-code text for ONE machine record.

Nothing here is specific to a machine maker. Every controller-dependent word comes from the machine record (app/cam/seed.json and the
machines a person adds): program start / end lines, tool-change block, home move, arc format (IJK / R / straight lines), canned cycles
on or off, tool-length compensation on or off, comment style, line numbers, decimals. Only the common ISO 6983 / RS274 motion words
are written by code: G0 G1 G2 G3, G81 G83 G84 G80 with G98, G43 H, F S T M (lathe: the feed-mode word from the record).

Neutral moves (setup frame, mm, absolute; lathe: x = DIAMETER, z along the spindle):
  {"t": "rapid", x/y/z}   {"t": "feed", x/y/z, "f"}   {"t": "arc", "cw", x, y, (z), "cx", "cy", "f"}
  (no dwell: the unit of G4 / G82 P differs between controls, so a generic program never relies on it)
  {"t": "cycle", "kind": drill|spot|peck|tap, "pts": [[x, y]], "z": bottom, "r": r-plane, "q": peck, "f", "pitch", "clear": z}
"""
from __future__ import annotations

import math
import re

AXES = ("x", "y", "z")


class _Fmt(dict):
    def __missing__(self, key):
        return "{" + key + "}"


def num(v: float, decimals: int) -> str:
    """Always with a decimal point: on many ISO controls 'X10' (no point) is read in the smallest unit, i.e. 0.010 mm."""
    s = f"{round(v, decimals):.{decimals}f}".rstrip("0")
    if s in ("-0.", "-"):
        s = "0."
    return s if "." in s else s + "."


def comment(text: str, style: str) -> str:
    text = re.sub(r"[()\n\r;]", " ", str(text)).strip()[:120].upper()
    return f"; {text}" if style == "semicolon" else f"({text})"


def fill(line: str, values: dict) -> str:
    try:
        return line.format_map(_Fmt(values))
    except (ValueError, IndexError):
        return line


class Writer:
    def __init__(self, m: dict):
        self.m, self.lines, self.op_of_line = m, [], []
        self.dec = int(m.get("decimals", 3))
        self.pos = {"x": None, "y": None, "z": None}
        self.motion = self.f = None
        self.op = None
        self.n = 0

    def put(self, text: str, op=None):
        if not text.strip():
            return
        if self.m.get("line_numbers") and not text.startswith(("%", "O", "(", ";")):
            self.n += int(self.m.get("line_step", 10))
            text = f"N{self.n} {text}"
        self.lines.append(text)
        self.op_of_line.append(op if op is not None else self.op)

    def c(self, text: str):
        self.put(comment(text, self.m.get("comment", "paren")))

    def reset_modal(self):
        self.motion = self.f = None
        self.pos = {"x": None, "y": None, "z": None}

    def move(self, g: str, tgt: dict, f: float | None = None, extra: str = ""):
        axes = []
        for a in AXES:
            v = tgt.get(a)
            if v is None:
                continue
            if self.pos[a] is None or num(self.pos[a], self.dec) != num(v, self.dec):
                axes.append(a.upper() + num(v, self.dec))
            self.pos[a] = v
        if not axes and not extra:                                            # nothing moves: no block (a zero-length move is a wasted line)
            return
        words = []
        if g != self.motion:
            words.append(g)
            self.motion = g
        words += axes
        if extra:
            words.append(extra)
        if f is not None and g != "G0":
            f = round(f, 1 if self.m.get("kind") == "mill" else 3)
            if f != self.f:
                words.append("F" + num(f, 1 if self.m.get("kind") == "mill" else 3))
                self.f = f
        if len(words) > (1 if words and words[0] == g else 0):
            self.put(" ".join(words))

    def arc(self, mv: dict):
        p0 = (self.pos["x"], self.pos["y"])
        if None in p0:
            raise ValueError("an arc needs a known start point")
        cx, cy, x1, y1 = mv["cx"], mv["cy"], mv["x"], mv["y"]
        if self.m.get("arc", "ijk") != "lines":
            # the block prints rounded points: put the centre on the bisector of the ROUNDED start and end (nearest the given centre), so
            # both ends are the same distance from it (a toolpath arc 0.0045 off its circle made a controller alarm)
            q0 = (round(p0[0], self.dec), round(p0[1], self.dec))
            q1 = (round(x1, self.dec), round(y1, self.dec))
            d = math.hypot(q1[0] - q0[0], q1[1] - q0[1])
            if d > 1e-9:
                mx, my = (q0[0] + q1[0]) / 2, (q0[1] + q1[1]) / 2
                ux, uy = -(q1[1] - q0[1]) / d, (q1[0] - q0[0]) / d
                s = (cx - mx) * ux + (cy - my) * uy
                cx, cy = mx + s * ux, my + s * uy
                p0 = q0
        r = math.hypot(p0[0] - cx, p0[1] - cy)
        a0, a1 = math.atan2(p0[1] - cy, p0[0] - cx), math.atan2(y1 - cy, x1 - cx)
        sweep = (a0 - a1) % (2 * math.pi) if mv["cw"] else (a1 - a0) % (2 * math.pi)
        if sweep < 1e-9:
            sweep = 2 * math.pi                                                 # a full circle
        mode = self.m.get("arc", "ijk")
        g = "G2" if mv["cw"] else "G3"
        if mode == "lines":
            tol = 0.002
            step = 2 * math.acos(max(-1.0, 1 - tol / r)) if r > tol else sweep
            k = max(1, math.ceil(sweep / step))
            sgn = -1 if mv["cw"] else 1
            for i in range(1, k + 1):
                t = a0 + sgn * sweep * i / k
                z = None if mv.get("z") is None else (self.pos["z"] + (mv["z"] - self.pos["z"]) * i / k if self.pos["z"] is not None else mv["z"])
                self.move("G1", {"x": cx + r * math.cos(t), "y": cy + r * math.sin(t), "z": z}, mv["f"])
            return
        if mode == "r" and sweep > math.pi * 1.999:                            # R cannot describe a full circle: two halves
            sgn = -1 if mv["cw"] else 1
            mid = {"x": cx + r * math.cos(a0 + sgn * math.pi), "y": cy + r * math.sin(a0 + sgn * math.pi), "cx": cx, "cy": cy,
                   "cw": mv["cw"], "f": mv["f"], "z": None if mv.get("z") is None else (self.pos["z"] + mv["z"]) / 2}
            self.arc(mid)
            self.arc({**mv})
            return
        self.motion = None                                                    # always state G2/G3 on arc blocks: clearer to read
        if mode == "r":
            extra = "R" + num(-r if sweep > math.pi else r, self.dec)
        else:
            extra = "I" + num(cx - p0[0], self.dec) + " J" + num(cy - p0[1], self.dec)
        tgt = {"x": x1, "y": y1, "z": mv.get("z")}
        words = [g]
        for a in AXES:                                                        # an arc always states its end point
            if tgt.get(a) is not None:
                words.append(a.upper() + num(tgt[a], self.dec))
                self.pos[a] = tgt[a]
        words.append(extra)
        f = round(mv["f"], 1)
        if f != self.f:
            words.append("F" + num(f, 1))
            self.f = f
        self.motion = g
        self.put(" ".join(words))


def _cycle(w: Writer, mv: dict, m: dict, rpm: float):
    kind, pts, z, r, clear = mv["kind"], mv["pts"], mv["z"], mv["r"], mv["clear"]
    if m.get("kind") == "mill" and m.get("canned_cycles"):
        w.move("G0", {"z": clear})
        w.move("G0", {"x": pts[0][0], "y": pts[0][1]})
        code = {"drill": "G81", "spot": "G81", "peck": "G83", "tap": "G84"}[kind]   # no G82/G4: the unit of the dwell P differs between controls
        feed = mv["pitch"] * rpm if kind == "tap" else mv["f"]
        words = ["G98", code, "X" + num(pts[0][0], w.dec), "Y" + num(pts[0][1], w.dec), "Z" + num(z, w.dec), "R" + num(r, w.dec)]
        if kind == "peck":
            words.append("Q" + num(mv["q"], w.dec))
        words.append("F" + num(round(feed, 1), 1))
        w.put(" ".join(words))
        w.motion, w.f = code, round(feed, 1)
        w.pos.update(x=pts[0][0], y=pts[0][1])
        for x, y in pts[1:]:
            w.put("X" + num(x, w.dec) + " Y" + num(y, w.dec))
            w.pos.update(x=x, y=y)
        w.put("G80")
        w.motion = None
        w.pos["z"] = clear                                                    # G98: back to the starting level
        return
    if kind == "tap":
        w.c("TAPPING NEEDS A TAPPING CYCLE: NOT AVAILABLE ON THIS MACHINE - TAP THESE HOLES BY HAND")
        for x, y in pts:
            w.c(f"TAP AT X{num(x, w.dec)} Y{num(y, w.dec)} TO Z{num(z, w.dec)}")
        return
    for x, y in pts:                                                          # drilling written out move by move (generic)
        w.move("G0", {"z": clear})
        w.move("G0", {"x": x, "y": y} if m.get("kind") == "mill" else {"x": x})
        w.move("G0", {"z": r})
        if kind == "peck":
            depth, top = r, r
            while depth > z + 1e-6:
                depth = max(z, depth - mv["q"])
                w.move("G1", {"z": depth}, mv["f"])
                w.move("G0", {"z": top})
                if depth > z + 1e-6:
                    w.move("G0", {"z": depth + 0.5})                          # back down to just above the last depth
        else:
            w.move("G1", {"z": z}, mv["f"])
            w.move("G0", {"z": r})
    w.move("G0", {"z": clear})


def post(plan: dict, m: dict) -> dict:
    """G-code text for a whole plan (all enabled operations, setup by setup) and which operation each line belongs to."""
    w = Writer(m)
    lathe = m.get("kind") == "lathe"
    codes = {"spindle_cw": "M03", "spindle_off": "M05", "coolant_on": "M08", "coolant_off": "M09", "tool_change": "M06", "stop": "M00", "end": "M30",
             **(m.get("codes") or {})}
    vals = {"program": plan.get("program", "1001"), "name": plan.get("name", "PART").upper()[:60], "safe_z": num(plan["safe_z"], w.dec),
            "safe_x": num(plan.get("safe_x", 0), w.dec), "max_rpm": int(m["max_rpm"]), **codes}
    vals["css_limit"] = fill(m.get("css_limit", ""), vals)
    for line in m.get("start", []):
        w.put(fill(line, vals), op="header")
    w.op = "header"
    w.c("GENERATED BY THE DRAWING-TO-SOLIDWORKS APP - A MACHINIST MUST REVIEW AND PROVE IT BEFORE RUNNING")
    w.c(f"MATERIAL {plan.get('material', '?')}")
    w.c(f"STOCK {plan.get('stock_text', '')}")
    tools = {}
    for op in plan["ops"]:
        if op.get("enabled", True) and op["tool"]["id"] not in tools:
            tools[op["tool"]["id"]] = op["tool"]
    for t in sorted(tools.values(), key=lambda t: t["number"]):
        w.c(f"T{t['number']} {t['name']}")
    current_tool, current_setup = None, None
    enabled = [op for op in plan["ops"] if op.get("enabled", True) and op.get("moves")]
    for op in enabled:
        w.op = op["id"]
        if op["setup"] != current_setup:
            s = next(s for s in plan["setups"] if s["id"] == op["setup"])
            if current_setup is not None:
                w.put(codes["spindle_off"])
                w.put(codes["coolant_off"])
                for line in m.get("home", []):
                    w.put(fill(line, vals))
                w.reset_modal()
                w.put(codes["stop"] + " " + comment(f"SETUP {s['id']}: {s['title']}", m.get("comment", "paren")))
            w.c(f"SETUP {s['id']}: {s['title']} - {s.get('note', '')}")
            w.put(s["offset"])
            current_setup = s["id"]
            current_tool = None
        t = op["tool"]
        w.c(f"OP {op['id']}: {op['title']}")
        if t["id"] != current_tool:
            if current_tool is not None:
                w.put(codes["coolant_off"])
                for line in m.get("home", []):
                    w.put(fill(line, vals))
                w.reset_modal()
            for line in m.get("tool_change_block", []):
                w.put(fill(line, {**vals, "tool": t["number"], "tool_name": t["name"].upper()[:60]}))
            current_tool = t["id"]
        if lathe:
            w.put(m.get("feed_per_rev", "G95"))
            if op.get("css"):
                cap = int(min(m["max_rpm"], op.get("rpm_cap", m["max_rpm"])))
                v2 = {**vals, "vc": int(round(op["vc"])), "max_rpm": cap}
                v2["css_limit"] = fill(m.get("css_limit", ""), v2)
                for line in m.get("css", []):
                    w.put(fill(line, v2))
            else:
                for line in m.get("rpm_mode", ["G97 S{rpm} {spindle_cw}"]):
                    w.put(fill(line, {**vals, "rpm": int(round(op["rpm"]))}))
        else:
            w.put(f"S{int(round(op['rpm']))} {codes['spindle_cw']}")
        if op.get("coolant", True):
            w.put(codes["coolant_on"])
        first = op["moves"][0]
        if lathe:
            w.move("G0", {"x": first.get("x", plan.get("safe_x")), "z": first.get("z")})
        else:
            fx, fy = (first["pts"][0] if first["t"] == "cycle" else (first.get("x"), first.get("y")))
            w.move("G0", {"x": fx, "y": fy})
            if m.get("tool_length_comp"):
                w.put(f"G43 H{t['number']} Z{num(plan['safe_z'], w.dec)}")
                w.pos["z"] = plan["safe_z"]
            else:
                w.move("G0", {"z": plan["safe_z"]})
        for mv in op["moves"]:
            kind = mv["t"]
            if kind == "rapid":
                w.move("G0", mv)
            elif kind == "feed":
                w.move("G1", mv, mv["f"])
            elif kind == "arc":
                w.arc(mv)
            elif kind == "cycle":
                _cycle(w, mv, m, op["rpm"])
        if lathe:
            w.move("G0", {"x": plan.get("safe_x")})
        else:
            w.move("G0", {"z": plan["safe_z"]})
    w.op = "footer"
    w.put(codes["spindle_off"])
    w.put(codes["coolant_off"])
    for line in m.get("home", []):
        w.put(fill(line, vals))
    for line in m.get("end", []):
        w.put(fill(line, vals))
    return {"code": "\n".join(w.lines) + "\n", "op_of_line": w.op_of_line}
