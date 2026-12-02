"""The machining plan, made INSIDE Fusion: from the part's features (read from Fusion's model), the person's material, the machine and
the tool library to setups, operations, tools, speeds and feeds. Standard library only: the same file runs in the app (tests, the
export of an app-made plan) and inside Fusion (the TealCam add-in), where there is no numpy and no app package.

Rules (the app's rule-based choice, read on Fusion's features instead of a mesh):
- a turned part (round about one axis) is turned: face, rough, finish, part off;
- otherwise milled from its thinnest side, then turned over to take off the gripping skin; holes facing other sides get a setup each;
- roughing: the biggest end mill up to a third of the part's width that reaches the depth; finishing: the biggest one whose radius fits
  the smallest inside corner; facing: the 50 mm face mill when the part is at least 25 mm wide;
- a hole: tapped when threaded and the tap (and its tap drill) is in the library and it goes through; drilled when a drill of its
  size exists and it goes through (pecked deeper than 3 x D); otherwise milled with the biggest end mill that fits; else reported;
- speeds and feeds: rpm = 1000 Vc / (pi D) inside the machine's limits, feed = rpm x teeth x fz (fz from the cutting table).

to_fusion() turns a plan (app-made or made here) into the operations the Fusion script builds; anything it cannot send is listed.
"""
import math

DIRS = ("+z", "-z", "+x", "-x", "+y", "-y")
OPPOSITE = {"+z": "-z", "-z": "+z", "+x": "-x", "-x": "+x", "+y": "-y", "-y": "+y"}
HOLDER_MM = 20.0                                                            # tool length inside the holder
GRIP_MM = 5.0                                                               # the gripping skin left for setup 2

# our operation kind -> Fusion strategy ids, best first (the script uses the first one this Fusion lists as compatible)
MILL = {"face": ["face"], "rough": ["adaptive", "adaptive2d", "pocket2d"], "finish": ["contour2d", "contour"],
        "spot": ["drill"], "drill": ["drill"], "tap": ["drill"], "hole_mill": ["drill", "bore"]}
TURN = {"face": ["turningFace", "turning_face"], "rough": ["turningProfileRoughing", "turning_profile_roughing", "turningRoughing"],
        "finish": ["turningProfileFinishing", "turning_profile_finishing", "turningProfile"],
        "groove": ["turningGroove", "turning_groove", "turningGrooveSingle"], "part_off": ["turningPart", "turning_part"],
        "bore": ["turningProfileRoughing", "turning_profile_roughing"], "centre": ["drill"], "drill": ["drill"]}
# our cycle -> Fusion drilling cycle ids, best first (the script tries each until this Fusion accepts one)
CYCLE = {"spot": ["drilling"], "drill": ["drilling"], "centre": ["drilling"], "peck": ["deep-drilling", "chip-breaking"],
         "tap": ["right-tapping", "tapping"], "bore_mill": ["bore-milling", "circular-pocket-milling"]}
TYPE = {"end_mill": "flat end mill", "face_mill": "face mill", "drill": "drill", "spot_drill": "spot drill", "centre_drill": "center drill",
        "tap": "tap right hand", "turn_rough": "turning general", "turn_finish": "turning general", "turn_groove": "turning grooving",
        "turn_bore": "turning boring"}
OLD_PROGRAM = "prepare the program again: it was saved before operations kept their holes and cycles"
TOOL_GEO = ("type", "diameter", "flutes", "flute_length", "overall_length", "corner_radius", "point_angle", "pitch")
# Fusion's tool type -> ours (the types the planner uses; ball / chamfer / turning tools are not planned from Fusion's library yet)
FROM_FUSION = {"flat end mill": "end_mill", "bull nose end mill": "end_mill", "face mill": "face_mill", "drill": "drill",
               "spot drill": "spot_drill", "center drill": "centre_drill", "tap right hand": "tap", "tap": "tap"}


def from_fusion(tools: list) -> list:
    """Fusion's tools (gather_catalog) as the planner's tool records. Each keeps `ref` (its library and index): Fusion then machines
    with that very tool. id = "fz:<library>#<index>"."""
    out = []
    for t in tools or []:
        kind = FROM_FUSION.get(str(t.get("type") or "").strip().lower())
        d = t.get("diameter_mm") or 0
        if not kind or d <= 0:
            continue
        material = str(t.get("tool_material") or "carbide").lower()
        out.append({"id": f"fz:{t['library']}#{t['index']}", "ref": {"library": t["library"], "index": t["index"]}, "type": kind,
                    "name": (str(t.get("description") or "").strip() or f"{t.get('type')} D{d:g}") + (f" (T{t['number']})" if t.get("number") else ""),
                    "diameter": d, "flutes": t.get("flutes") or (2 if kind == "end_mill" else 1), "flute_length": t.get("flute_length_mm") or 0,
                    "overall_length": t.get("overall_length_mm") or 0, "tool_material": "hss" if material.startswith("hss") else "carbide",
                    "corner_radius": t.get("corner_radius_mm") or 0, "point_angle": t.get("point_angle") or 0, "pitch": t.get("pitch_mm") or 0,
                    "number": t.get("number"), "holder": t.get("holder") or "", "source": "fusion"})
    return out


# ------------------------------------------------------------------ cutting data
def cutting_row(tool: dict, group: str, rows: list) -> dict:
    """The cutting data for this tool in this ISO group: same type and tool material, else the same type in any tool material."""
    hit = [r for r in rows if r["tool_type"] == tool["type"] and r["tool_material"] == tool.get("tool_material") and r["iso_group"] == group] or \
          [r for r in rows if r["tool_type"] == tool["type"] and r["iso_group"] == group]
    if not hit:
        raise ValueError(f"no cutting data for a {tool['type'].replace('_', ' ')} in ISO group {group}")
    return hit[0]


def cutting_values(tool: dict, data: dict, machine: dict, ae=None) -> dict:
    """rpm = 1000 Vc / (pi D) inside the machine's limits; feed = rpm x teeth x fz (chip thinning when ae < D/2, at most x1.6); a tap
    feeds one pitch per turn; plunge 40 %."""
    D = tool.get("diameter") or 1
    kind = tool["type"]
    teeth = tool.get("flutes") or 1 if kind in ("end_mill", "face_mill") else 1
    fz = tool["pitch"] if kind == "tap" else min(max(data["feed_per_d"] * D, data["feed_min"]), data["feed_max"])
    rpm = min(max(1000 * data["vc"] / (math.pi * D), machine["min_rpm"]), machine["max_rpm"])
    thin = min(1 / math.sqrt(1 - (1 - 2 * ae / D) ** 2), 1.6) if ae and kind == "end_mill" and ae < D / 2 else 1.0
    rpm = round(rpm)
    if kind == "tap":                                                           # rigid tapping: F = S x pitch exactly, from the S written
        feed = round(rpm * tool["pitch"], 3)
    else:
        feed = round(min(rpm * teeth * fz * thin, machine["max_feed"]), 1)
    return {"rpm": rpm, "feed": feed, "fz": round(fz, 4), "ap": data.get("ap_per_d", 0) * D, "ae": data.get("ae_per_d", 0) * D}


# ------------------------------------------------------------------ the plan
def plan(features: dict, material: dict, machine: dict, tools: list, cutting: list, chosen: dict | None = None) -> dict:
    """The machining plan for one part from Fusion's features. `chosen`: the tools the person confirmed ({"face"|"rough"|"finish":
    tool id}); a chosen tool that cannot work on this part is replaced by the rule's choice, with a warning. Returns the plan as the
    app keeps a program's plan: choice, setups, ops (each with its tool's geometry), stock, notes and warnings."""
    group = material.get("iso_group") or material["group"]
    lathe = machine.get("kind") == "lathe"
    if lathe and not features.get("turned"):
        raise ValueError(f"the part is not round about one axis: it cannot be turned on {machine['name']}; choose a mill")
    if lathe:
        return _turning(features, material, machine, tools, cutting, group)
    out = _milling(features, material, machine, tools, cutting, group, (chosen or {}).get("tools") or {})
    if features.get("turned"):
        out["warnings"].append(f"The part is round about its {features['turned']['axis'].upper()} axis: a lathe would make it better than "
                               f"{machine['name']}.")
    return out


class _Numbers:
    def __init__(self):
        self.n = {}

    def __call__(self, tid):
        return self.n.setdefault(tid, len(self.n) + 1)


def _op(ops, setup, kind, title, t, num, cv, **kw):
    ops.append({"id": len(ops) + 1, "setup": setup, "kind": kind, "title": title, "rpm": cv["rpm"], "feed": cv["feed"], "fz": cv["fz"],
                "tool": t["name"], "tool_id": t["id"], "number": num(t["id"]), "tool_geo": {k: t[k] for k in TOOL_GEO if t.get(k) is not None},
                **kw})


def _tap_drill(tap: dict, drills: dict):
    """The tap drill: the library drill closest to nominal - pitch, within 0.1 mm (M8 x 1.25 -> 6.8, the standard size, not 6.75)."""
    want = tap["diameter"] - tap["pitch"]
    best = min(drills.values(), key=lambda t: abs(t["diameter"] - want), default=None)
    return best if best and abs(best["diameter"] - want) <= 0.1 + 1e-9 else None


def _milling(f, material, machine, tools, cutting, group, picked=None) -> dict:
    by_id = {t["id"]: t for t in tools}
    ems = sorted([t for t in tools if t["type"] == "end_mill"], key=lambda t: t["diameter"])
    drills = {round(t["diameter"], 2): t for t in tools if t["type"] == "drill"}
    taps = {round(t["diameter"], 2): t for t in tools if t["type"] == "tap"}
    if not ems:
        raise ValueError("the tool library has no end mill")
    size = f["size"]                                                           # model X, Y, Z in mm
    axis = min(range(3), key=lambda i: size[i])
    up = "+" + "xyz"[axis]
    depth = size[axis]
    width = min(size[i] for i in range(3) if i != axis)
    reach = [t for t in ems if t["overall_length"] - HOLDER_MM >= depth]
    rough = ([t for t in reach if t["diameter"] <= min(16, width / 3)] or reach or ems[:1])[-1]
    rmin = f.get("inside_corner_min_radius")
    fin = [t for t in reach if t["diameter"] <= rough["diameter"] and (rmin is None or t["diameter"] / 2 <= rmin - 0.05)]
    finish = fin[-1] if fin else ems[0]
    nearest = lambda kind, d: min((t for t in tools if t["type"] == kind), key=lambda t: abs(t["diameter"] - d), default=None)
    face = (nearest("face_mill", 50) or rough) if width >= 25 else rough     # the face mill nearest 50 mm, from whichever library
    spot = nearest("spot_drill", 10)
    warnings, notes = [], []
    reaches = lambda t: t["overall_length"] - HOLDER_MM >= depth
    fits_corner = lambda t: rmin is None or t["diameter"] / 2 <= rmin - 0.05
    for role, ok, why in (("face", lambda t: t["type"] in ("face_mill", "end_mill"), "not a face mill or end mill"),
                          ("rough", lambda t: t["type"] == "end_mill" and reaches(t), f"not an end mill that reaches {depth:g} mm"),
                          ("finish", lambda t: t["type"] == "end_mill" and reaches(t) and fits_corner(t),
                           f"not an end mill that reaches {depth:g} mm" + (f" with a radius under the R{rmin:g} corners" if rmin else ""))):
        want = by_id.get((picked or {}).get(role)) if (picked or {}).get(role) else None
        if want is None:
            continue
        if ok(want):
            face, rough, finish = (want, rough, finish) if role == "face" else (face, want, finish) if role == "rough" else (face, rough, want)
            notes.append(f"{role.capitalize()}: {want['name']} (confirmed).")
        else:
            warnings.append(f"The confirmed {role} tool {want['name']} is {why}: the rule's choice is used instead.")
    holes = {d: [] for d in DIRS}
    for h in f.get("holes") or []:
        holes.setdefault(h["up"], []).append(h)
    biggest = 0.0
    hole_tools = {}                                                           # hole index -> (action, tool, tap)
    for d in DIRS:
        for h in holes.get(d, []):
            hd = round(h["d"], 2)
            tap = taps.get(hd) or next((t for t in taps.values() if abs(t["diameter"] - t["pitch"] - h["d"]) < 0.11), None)
            dr = _tap_drill(tap, drills) if tap else None
            if h.get("threaded") and tap and dr and h["through"]:
                hole_tools[id(h)] = ("tap", dr, tap)
                biggest = max(biggest, dr["diameter"])
            elif h["through"] and hd in drills:
                hole_tools[id(h)] = ("drill", drills[hd], None)
                biggest = max(biggest, h["d"])
            else:
                mill = [t for t in ems if t["diameter"] <= h["d"] - 0.5 and t["overall_length"] - HOLDER_MM >= h["depth"]]
                hole_tools[id(h)] = ("mill", mill[-1], None) if mill else ("none", None, None)
    stock = {"side": 2.0, "top": 1.0, "bottom": round(max(GRIP_MM, 0.3 * biggest + 2), 1)}
    setups_dirs = [up, OPPOSITE[up]] + [d for d in DIRS if d not in (up, OPPOSITE[up]) and holes.get(d)]
    offsets = machine.get("work_offsets") or ["G54"]
    num = _Numbers()
    ops, setups = [], []
    for i, d in enumerate(setups_dirs, 1):
        main = i <= 2
        title = f"top ({d} up)" if i == 1 else f"turned over ({d} up)" if i == 2 else f"holes from {d}"
        setups.append({"id": i, "offset": offsets[(i - 1) % len(offsets)], "title": title, "up": d,
                       "note": "X0 Y0 = lower-left corner of the part, Z0 = its top on this side"})
        if main:
            fv = cutting_values(face, cutting_row(face, group, cutting), machine)
            _op(ops, i, "face", "Face the top to Z0" if i == 1 else "Face off the gripping skin", face, num, fv)
            rdata = cutting_row(rough, group, cutting)
            rv = cutting_values(rough, rdata, machine, ae=rdata["ae_per_d"] * rough["diameter"])
            _op(ops, i, "rough", f"Rough with D{rough['diameter']:g} (adaptive)", rough, num, rv)
            nv = cutting_values(finish, cutting_row(finish, group, cutting), machine)
            _op(ops, i, "finish", f"Finish the walls with D{finish['diameter']:g}", finish, num, nv)
        hs = holes.get(d, [])
        drilled = [h for h in hs if hole_tools[id(h)][0] in ("drill", "tap")]
        if drilled and spot:
            sv = cutting_values(spot, cutting_row(spot, group, cutting), machine)
            _op(ops, i, "spot", f"Spot-drill {len(drilled)} hole(s)", spot, num, sv, cycle="spot")
        for h in hs:
            action, t, tap = hole_tools[id(h)]
            hole = {k: h.get(k) for k in ("d", "depth", "through", "x", "y")}
            if action in ("drill", "tap"):
                dv = cutting_values(t, cutting_row(t, group, cutting), machine)
                peck = h["depth"] > 3 * t["diameter"]
                _op(ops, i, "drill", f"{'Peck-drill' if peck else 'Drill'} D{t['diameter']:g}" + (" (tap drill)" if tap else ""), t, num, dv,
                    cycle="peck" if peck else "drill", q=t["diameter"], hole={**hole, "d": h["d"]})
                if tap:
                    tv = cutting_values(tap, cutting_row(tap, group, cutting), machine)
                    _op(ops, i, "tap", f"Tap {tap['name']}", tap, num, tv, cycle="tap", pitch=tap["pitch"], hole={**hole, "d": h["d"]})
            elif action == "mill":
                mv = cutting_values(t, cutting_row(t, group, cutting), machine)
                _op(ops, i, "hole_mill", f"Mill hole D{h['d']:g} with D{t['diameter']:g}", t, num, mv, cycle="bore_mill", hole=hole)
            else:
                warnings.append(f"Hole D{h['d']:g} from {d}: no tool in the library fits it; it is not made.")
            if h.get("counterbore"):
                warnings.append(f"Hole D{h['d']:g} from {d} has a counterbore / countersink: only the main hole is planned.")
    W = [size[i] for i in range(3) if i != axis]
    choice = {"process": "mill", "material_id": material["id"], "machine_id": machine["id"], "setups": setups_dirs, "stock": stock,
              "tools": {"face": face["id"], "rough": rough["id"], "finish": finish["id"], "spot": spot["id"] if spot else None},
              "reasons": [f"Planned in Fusion: the thinnest side ({up}) is machined from above, then the part is turned over to take off "
                          f"the {stock['bottom']:g} mm gripping skin.",
                          f"Rough with D{rough['diameter']:g}: the biggest end mill up to a third of the part's width that reaches {depth:g} mm.",
                          f"Finish with D{finish['diameter']:g}: " + (f"its radius fits the smallest inside corner R{rmin:g}." if rmin
                                                                       else "no rounded inside corner limits it.")]}
    notes.append(f"{len(f.get('holes') or [])} hole(s) found by Fusion's hole recognition.")
    return {"choice": choice, "source": "fusion", "setups": setups, "ops": ops, "notes": notes, "warnings": warnings,
            "stock": {"x0": -stock["side"], "x1": W[0] + stock["side"], "y0": -stock["side"], "y1": W[1] + stock["side"], "top": stock["top"],
                      "bottom": -depth - stock["bottom"]},
            "stock_text": f"{W[0] + 2 * stock['side']:.1f} X {W[1] + 2 * stock['side']:.1f} X {depth + stock['top'] + stock['bottom']:.1f} MM BLOCK"}


def _turning(f, material, machine, tools, cutting, group) -> dict:
    t = f["turned"]
    by_type = {}
    for x in tools:
        by_type.setdefault(x["type"], []).append(x)
    pick = lambda kind: (by_type.get(kind) or [None])[0]
    rough, finish, groove = pick("turn_rough"), pick("turn_finish"), pick("turn_groove")
    if not (rough and finish):
        raise ValueError("the tool library has no turning tools")
    num = _Numbers()
    ops = []
    D = float(t["max_diameter"])

    def tv(tool):
        row = cutting_row(tool, group, cutting)
        rpm = min(max(1000 * row["vc"] / (math.pi * max(D, 1)), machine["min_rpm"]), machine["max_rpm"])
        f_rev = (row["feed_min"] + row["feed_max"]) / 2
        return {"rpm": round(rpm), "feed": round(rpm * f_rev, 1), "fz": round(f_rev, 4)}
    _op(ops, 1, "face", "Face the front", rough, num, tv(rough))
    _op(ops, 1, "rough", f"Rough the outside from the D{D + 2:g} bar", rough, num, tv(rough))
    _op(ops, 1, "finish", "Finish the outside profile", finish, num, tv(finish))
    warnings = []
    if groove:
        _op(ops, 1, "part_off", f"Part off at Z-{t['length']:g}", groove, num, tv(groove))
    else:
        warnings.append("No grooving tool in the library: part off by hand.")
    if t.get("bore_diameter_min"):
        warnings.append(f"A bore of D{t['bore_diameter_min']:g} on the axis is not planned in Fusion yet: drill / bore it by hand.")
    choice = {"process": "lathe", "material_id": material["id"], "machine_id": machine["id"], "setups": [f"+{t['axis']}"],
              "stock": {"diameter": 2.0, "face": 1.0, "part_off": 3.0},
              "reasons": ["Planned in Fusion: the part is round about one axis, so it is turned."]}
    return {"choice": choice, "source": "fusion", "facts": {"turned": {"axis": t["axis"]}},
            "setups": [{"id": 1, "offset": (machine.get("work_offsets") or ["G54"])[0], "title": "chuck the bar", "up": f"+{t['axis']}"}],
            "ops": ops, "notes": [], "warnings": warnings, "stock_text": f"D{D + 2:g} BAR"}


# ------------------------------------------------------------------ a plan -> the operations Fusion builds
def to_fusion(plan_: dict, tools_by_id: dict) -> dict:
    """setups, ops, skipped and process for the Fusion script, from a plan (made here or by the app). Every operation either becomes a
    Fusion operation or is listed in `skipped` with the reason: none is dropped."""
    choice = plan_.get("choice") or {}
    turning = choice.get("process") == "lathe"
    table = TURN if turning else MILL
    ops, groups, skipped = [], {}, []
    for op in plan_.get("ops", []):
        if op.get("enabled") is False:
            continue
        if op["kind"] not in table:
            skipped.append({"title": op["title"], "why": f"no Fusion strategy for '{op['kind']}' operations yet"})
            continue
        t = {**(tools_by_id.get(op["tool_id"]) or {}), **(op.get("tool_geo") or {})}
        tool = {"number": op["number"], "name": op["tool"], "type": TYPE.get(t.get("type"), "flat end mill"), "diameter": t.get("diameter"),
                "ref": t.get("ref"),                                            # Fusion's own tool (library + index), when chosen from it
                "flutes": t.get("flutes"), "flute_length": t.get("flute_length"), "overall_length": t.get("overall_length"),
                "corner_radius": t.get("corner_radius") or 0, "point_angle": t.get("point_angle"), "pitch": op.get("pitch") or t.get("pitch")}
        item = {"setup": op["setup"], "kind": op["kind"], "title": op["title"], "strategies": table[op["kind"]], "tool": tool,
                "rpm": op.get("rpm"), "feed": op.get("feed")}
        cycle = op.get("cycle") or ("centre" if op["kind"] == "centre" else None)
        if cycle in CYCLE:
            item["cycles"] = CYCLE[cycle]
            if cycle == "peck" and op.get("q"):
                item["peck_mm"] = op["q"]
        if op["kind"] == "finish" and not turning:
            item["geometry"] = "silhouette"                                  # the walls: the part's outline seen from this setup's top
        if op["kind"] in ("spot", "drill", "tap", "hole_mill", "centre") and not turning:
            hole = op.get("hole") or {}
            if op["kind"] == "spot":
                d = None                                                      # every hole this setup drills
            elif hole.get("d"):
                d = hole["d"]
            elif op["kind"] == "drill":
                d = tool["diameter"]                                          # an older program: the drill's own size
            else:
                skipped.append({"title": op["title"], "why": OLD_PROGRAM})
                continue
            item["hole_diameter"] = d
            key = (op["setup"], op["kind"], op["tool_id"], cycle, d)          # one Fusion operation per tool, cycle and hole size: it takes them all
            if key in groups:
                groups[key]["count"] += 1
                groups[key]["title"] = f"{op['kind']} {('D%g' % d) if d else 'all holes'} x{groups[key]['count']}"
                continue
            item["count"] = 1
            groups[key] = item
        if turning and op["kind"] in ("drill", "centre"):
            item["hole_diameter"] = tool["diameter"]                          # the hole on the axis
        ops.append(item)
    ups = choice.get("setups") or ["+z"]
    if turning:
        axis = ((plan_.get("facts") or {}).get("turned") or {}).get("axis") or "z"
        setups = [{"id": s["id"], "title": s["title"], "up": f"+{axis}", "wcs": s["offset"]} for s in plan_.get("setups", [])]
    else:
        setups = [{"id": s["id"], "title": s["title"], "up": s.get("up") or ups[min(s["id"], len(ups)) - 1], "wcs": s["offset"]}
                  for s in plan_.get("setups", [])]
    st = choice.get("stock") or {}
    return {"process": "turning" if turning else "milling", "setups": setups, "ops": ops, "skipped": skipped,
            "stock": {"side": st.get("side", st.get("diameter", 2)), "top": st.get("top", 1), "bottom": st.get("bottom", 0)}}
