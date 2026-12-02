"""Machining for one built part: the facts the AI plans from, the AI's choices (checked), the toolpaths, the G-code, the checks.

The AI chooses (machine, process, setups, tools from the library, cutting values within the library's ranges, which holes are drilled
or tapped) and says why. It never writes coordinates: the geometry engine (mill.py / lathe.py) computes every move from the SolidWorks
mesh and the post-processor writes the machine's dialect. A choice that breaks a rule is sent back once with the reasons; if it is still
wrong (or no AI is reachable) the safe rule-based choice is used and the panel says so. A person reviews, edits and approves every program.
"""
from __future__ import annotations

import re
import json

import numpy as np

from . import db, gcode, lathe, mill

DIRS = ("+z", "+y", "+x")
OPPOSITE = {"+z": "-z", "-z": "+z", "+y": "-y", "-y": "+y", "+x": "-x", "-x": "+x"}

SYSTEM = """You are a senior CNC process planner. You plan how to machine ONE part on the shop's machines with the shop's tools.
You never write G-code or coordinates: a geometry engine computes the exact toolpaths from the 3D model; you make the decisions.

Decide, using ONLY the facts given (part analysis, materials, machines, tool library, cutting data):
- material_id: the part's material from "materials" - the one "fixed_material" names, else the one the drawing's material text
  ("drawing_material_text") describes; with no text, the most likely material for this kind of part (say so in the reasons).
- process: "mill" (3-axis) or "lathe" (only when the part is turned: "turned" is not null). A turned part with cross holes is still
  turned on the lathe; the holes it cannot make are listed for a later milling setup.
- machine_id: a machine of that kind whose travel holds the stock and whose spindle reaches the speeds.
- mill: setups (the first is "+z", "+y" or "+x" - pick the one whose analysis needs the least depth and fewest unreachable features;
  add its opposite as the second setup to remove the gripping skin and reach the underside; then, only for holes the first setups
  cannot reach, extra setups "+z" / "+y" / "+x"); give every hole "setup" = its 1-based setup number (holes are listed per direction
  in that direction's analysis; the turned-over setup makes no holes),
  stock allowances in mm (side, top, bottom: bottom is the gripping skin, at least 0.3 x the largest drill + 1),
  tools by id: face (face_mill, or an end_mill when the stock is narrow), rough (end_mill), finish (end_mill whose radius is SMALLER than
  the smallest inside corner radius, and long enough to reach the depth), spot (spot_drill), and for every hole: action "drill" (a drill
  of exactly the hole's diameter), "tap" (the hole's thread: tap drill = nominal - pitch, and the tap) or "mill" (no matching drill,
  blind holes, large holes).
- lathe: tools rough (turn_rough), finish (turn_finish), groove (turn_groove, for grooves at least its width), bore (turn_bore, when the
  bore is at least its minimum diameter), drill (a drill smaller than the bore, for the axial hole), centre (centre_drill); stock bar
  diameter allowance and face / part-off allowances.
- cutting: optional per tool id {"vc": m/min, "fz": mm per tooth or per rev} - stay inside the given cutting data (vc 50-110 % of the
  table, fz between feed_min and feed_max); leave it out to use the table.
- allowance: radial stock left by roughing for finishing (0.2-0.5 mm).
Prefer: the biggest rigid tool that fits for roughing; few tool changes; drilling over milling for matching through holes.
Each mill setup lists "tools_that_fit" (enough reach for its depth, and for finishing a radius under its smallest inside corner):
choose rough and finish from those lists for the setup you pick. If no setup has a finishing tool, the part needs another process.
Explain each decision in one short sentence in "reasons" (the person reviewing the program reads them).

Answer with JSON only:
{"material_id": "...", "process": "mill"|"lathe", "machine_id": "...", "setups": ["+z", "-z"], "stock": {"side": 2, "top": 1, "bottom": 5},
 "allowance": 0.3, "tools": {"face": "id", "rough": "id", "finish": "id", "spot": "id", "groove": "id", "bore": "id", "drill": "id",
 "centre": "id"}, "holes": [{"key": "h1", "setup": 1, "action": "drill"|"tap"|"mill", "drill": "id", "tap": "id"}],
 "cutting": {"tool id": {"vc": 0, "fz": 0}}, "reasons": ["..."]}"""


# ------------------------------------------------------------------ the part
_MESHES: dict = {}


def part_inputs(rid: str, part_id: str) -> dict:
    """The built part's mesh, its build list's thread notes, and the drawing's material text."""
    from app.preview import read_stl
    from app.web.parts import latest_lists
    from app.web.server import PART_LISTS, RESULTS, WORKFLOW, load_batch
    batch = load_batch(rid) or {}
    item = next((it for it in batch.get("items", []) if it["part_id"] == part_id), None)
    if not item or not item.get("job_id"):
        raise ValueError("Build this part in SolidWorks first: machining starts from the built model")
    path = WORKFLOW.artifact(item["job_id"], "mesh")
    stamp = (str(path), path.stat().st_mtime_ns)
    if _MESHES.get("stamp") != stamp:                                         # the same built part keeps one mesh object: its sections,
        _MESHES.update(stamp=stamp, tri=read_stl(path))                       # analysis and frames are computed once per build
    tri = _MESHES["tri"]
    threads = {}
    art = latest_lists(PART_LISTS, rid).get(part_id) or {}
    for it in (art.get("draft") or {}).get("items", []):
        p = it.get("params") or {} if isinstance(it, dict) else {}
        if p.get("thread_note") and p.get("diameter"):
            threads[round(float(p["diameter"]), 2)] = str(p["thread_note"])
    material = ""
    try:
        result = json.loads((RESULTS / f"{rid}.json").read_text(encoding="utf-8"))
        material = ((result.get("drawing_model") or {}).get("title_block") or {}).get("material") or ""
    except (OSError, ValueError):
        pass
    return {"tri": tri, "name": item["name"], "job_id": item["job_id"], "threads": threads, "material_text": material}


def turned(tri: np.ndarray) -> dict | None:
    """Is the part a turned part? The axis whose cross-sections are circles about one centre line (lathe.profile does the rest)."""
    v = tri.reshape(-1, 3)
    lo, hi = v.min(0), v.max(0)
    size = hi - lo
    best = None
    for ax in range(3):
        o = [i for i in range(3) if i != ax]
        if abs(size[o[0]] - size[o[1]]) > 0.01 * max(size[o]) + 0.05:
            continue
        prof = lathe.profile(tri, ax)
        if prof and (best is None or prof["round_fraction"] > best["round_fraction"]):
            best = prof
    return best if best and best["round_fraction"] > 0.6 else None


def facts(tri: np.ndarray, threads: dict) -> dict:
    v = tri.reshape(-1, 3)
    size = v.max(0) - v.min(0)
    t = turned(tri)
    out = {"size_mm": [round(float(x), 3) for x in size], "turned": None, "mill_setups": {}}
    if t:
        out["turned"] = {k: t[k] for k in ("axis", "length", "max_diameter", "bore_diameter_min", "bore_depth", "grooves", "back_faces",
                                           "not_round")}
    ems = [t for t in db.tools("end_mill")]
    for d in DIRS:
        a = mill.analyse(tri, d)
        for h in a["holes"]:
            th = threads.get(round(h["d"], 2))
            if th:
                h["thread"] = th
        reach = [t for t in ems if t["overall_length"] - 20 >= a["depth"]]
        rmin = a["inside_corner_min_radius"]
        a["tools_that_fit"] = {                                               # facts for the planner: what can physically work here
            "rough": [t["id"] for t in reach],
            "finish": [t["id"] for t in reach if rmin is None or t["diameter"] / 2 <= rmin],
            "note": f"needs {a['depth'] + 20:g} mm of tool length (depth + ~20 mm in the holder)"
                    + (f"; a finishing radius no bigger than the smallest inside corner R{rmin:g}" if rmin else "")}
        out["mill_setups"][d] = a
    return out


# ------------------------------------------------------------------ choices
def library() -> dict:
    tools = db.tools()
    cut = db.rows("SELECT tool_type, tool_material, iso_group, vc, feed_per_d, feed_min, feed_max, ap_per_d, ae_per_d FROM cutting_data")
    return {"cutting_data": cut, "tools": [{k: t[k] for k in ("id", "type", "name", "diameter", "flutes", "flute_length", "overall_length", "tool_material",
                                         "corner_radius", "pitch")} for t in tools]}


MATERIAL_WORDS = [("al7075", r"7075"), ("al6061", r"\balu|alumin|6061|6082|al\b|almg|alsi"), ("ss316", r"316"),
                  ("ss304", r"stainless|inox|304|1\.43"), ("gray_iron", r"grey iron|gray iron|cast iron|gg\d|gjl"),
                  ("ductile_iron", r"ductile|nodular|gjs|ggg"), ("ti64", r"titan|ti-?6al"), ("nickel718", r"inconel|718|nickel"),
                  ("brass", r"brass|cuzn|ms58"), ("copper", r"copper|cu-etp"), ("steel_alloy", r"4140|42crmo|alloy steel|en19"),
                  ("steel_low", r"1018|s235|s275|mild steel|1020|st37"), ("hardened", r"hrc|hardened"),
                  ("steel_med", r"1045|c45|en8|steel")]


def guess_material(text: str) -> tuple[str, str]:
    """The drawing's material text -> a library material; medium-carbon steel when nothing matches (said so)."""
    low = (text or "").lower()
    for mid, pattern in MATERIAL_WORDS:
        if re.search(pattern, low):
            return mid, f"Material from the drawing ('{text}')."
    return "steel_med", ("The drawing names no material: medium-carbon steel 1045 / C45 is assumed. Change it if the part is made of "
                         "something else.")


def rule_choice(f: dict, machines: list[dict], group: str, material_id: str = "steel_med") -> dict:
    """The safe choice without the AI (and the fallback when the AI's choice breaks a rule)."""
    tools = {t["id"]: t for t in db.tools()}
    ems = sorted([t for t in tools.values() if t["type"] == "end_mill"], key=lambda t: t["diameter"])
    if f.get("turned"):
        t = f["turned"]
        lathes = [m for m in machines if m["kind"] == "lathe" and m["travel"]["x"] >= t["max_diameter"] + 6 and m["travel"]["z"] >= t["length"] + 30]
        m = max(lathes, key=lambda m: (m.get("tool_change") == "auto", m["max_rpm"])) if lathes else None
        if m:
            bore_tools = [x for x in tools.values() if x["type"] == "turn_bore" and x["diameter"] <= (t["bore_diameter_min"] or 0)]
            drills = sorted([x for x in tools.values() if x["type"] == "drill" and x["diameter"] <= (t["bore_diameter_min"] or 0) - 1],
                            key=lambda x: x["diameter"])
            return {"material_id": material_id, "process": "lathe", "machine_id": m["id"], "stock": {"diameter": 2.0, "face": 1.0, "part_off": 3.0}, "allowance": 0.3,
                    "tools": {"rough": "tr_rough", "finish": "tr_finish", "groove": "tr_groove3", "centre": "tr_centre",
                              "bore": bore_tools[0]["id"] if bore_tools else None, "drill": drills[-1]["id"] if drills else None},
                    "reasons": ["Rule-based: the part is round about one axis, so it is turned."]}
    up = min(DIRS, key=lambda d: f["mill_setups"][d]["depth"])
    a = f["mill_setups"][up]
    size = a["size"]
    fits = [m for m in machines if m["kind"] == "mill" and m["travel"]["x"] >= size[0] + 4 and m["travel"]["y"] >= size[1] + 4
            and m["travel"]["z"] >= size[2] + 50]
    m = max(fits or [m for m in machines if m["kind"] == "mill"],
            key=lambda m: (m.get("tool_change") == "auto", bool(m.get("canned_cycles")), bool(m.get("tool_length_comp")), -m["min_rpm"]))
    fit = [t for t in ems if t["diameter"] <= min(16, min(size[0], size[1]) / 3) and t["overall_length"] - 20 >= a["depth"]] or ems[:1]
    rough = fit[-1]
    rmin = a["inside_corner_min_radius"]
    fin = [t for t in ems if t["diameter"] <= rough["diameter"] and (rmin is None or t["diameter"] / 2 <= rmin - 0.05)
           and t["overall_length"] - 20 >= a["depth"]]
    finish = (fin[-1] if fin else ems[0])
    drills = {round(t["diameter"], 2): t for t in tools.values() if t["type"] == "drill"}
    taps = {round(t["diameter"], 2): t for t in tools.values() if t["type"] == "tap"}
    hole_plan = []
    for h in a["holes"]:
        d = round(h["d"], 2)
        if h.get("thread") and d in taps and round(d - taps[d]["pitch"], 2) in drills and h["through"]:
            hole_plan.append({"key": h["key"], "setup": 1, "action": "tap", "drill": drills[round(d - taps[d]["pitch"], 2)]["id"], "tap": taps[d]["id"]})
        elif h["through"] and d in drills:
            hole_plan.append({"key": h["key"], "setup": 1, "action": "drill", "drill": drills[d]["id"]})
        else:
            hole_plan.append({"key": h["key"], "setup": 1, "action": "mill"})
    biggest = max([tools[h["drill"]]["diameter"] for h in hole_plan if h.get("drill")] or [0])
    face = "fm50" if min(size[0], size[1]) >= 25 and "fm50" in tools else rough["id"]
    return {"material_id": material_id, "process": "mill", "machine_id": m["id"], "setups": [up, OPPOSITE[up]], "stock": {"side": 2.0, "top": 1.0,
            "bottom": round(max(5.0, 0.3 * biggest + 2), 1)}, "allowance": 0.3,
            "tools": {"face": face, "rough": rough["id"], "finish": finish["id"], "spot": "sp10"}, "holes": hole_plan,
            "reasons": [f"Rule-based: the thinnest direction ({up}) is machined from above; the part is then turned over to remove the skin.",
                        f"Rough with D{rough['diameter']:g}: the biggest end mill up to a third of the part's width that reaches the depth.",
                        f"Finish with D{finish['diameter']:g}: " + (f"its radius fits the smallest inside corner R{rmin:g}." if rmin else
                                                                     "there is no rounded inside corner to limit it.")]}


def check_choice(c: dict, f: dict, machines: list[dict], group: str) -> list[str]:
    """Every reason the choice cannot be built safely (empty = accepted)."""
    errs = []
    tools = {t["id"]: t for t in db.tools()}
    m = next((x for x in machines if x["id"] == c.get("machine_id")), None)
    if c.get("process") not in ("mill", "lathe"):
        return ["process must be 'mill' or 'lathe'"]
    if c.get("material_id") not in {x["id"] for x in db.materials()}:
        return [f"material_id {c.get('material_id')!r} is not one of the materials given"]
    if not m:
        return [f"machine_id {c.get('machine_id')!r} is not one of the machines given"]
    if m["kind"] != c["process"]:
        errs.append(f"machine {m['id']} is a {m['kind']}, not a {c['process']}")
    want = {"face": ("face_mill", "end_mill"), "rough": ("end_mill", "turn_rough"), "finish": ("end_mill", "turn_finish"), "spot": ("spot_drill",),
            "groove": ("turn_groove",), "bore": ("turn_bore",), "drill": ("drill",), "centre": ("centre_drill",)}
    for role, tid in (c.get("tools") or {}).items():
        if tid is None:
            continue
        if tid not in tools:
            errs.append(f"tool {tid!r} ({role}) is not in the library")
        elif role in want and tools[tid]["type"] not in want[role]:
            errs.append(f"tool {tid} is a {tools[tid]['type']}, not usable as {role}")
    if errs:
        return errs
    T = c.get("tools") or {}
    kinds = {"lathe": {"rough": "turn_rough", "finish": "turn_finish"}, "mill": {"rough": "end_mill", "finish": "end_mill"}}[c["process"]]
    for role, kind in kinds.items():
        if T.get(role) and tools[T[role]]["type"] != kind:
            errs.append(f"for {c['process']} work the {role} tool must be a {kind.replace('_', ' ')}")
    if errs:
        return errs
    if c["process"] == "lathe":
        t = f.get("turned")
        if not t:
            return ["the part is not turned (no round axis): use process 'mill'"]
        for role in ("rough", "finish"):
            if not T.get(role):
                errs.append(f"choose a {role} tool")
        if t["max_diameter"] + 2 * float((c.get("stock") or {}).get("diameter", 2)) > m["travel"]["x"]:
            errs.append(f"the bar (D{t['max_diameter']:g} + allowance) is larger than machine {m['id']}'s X travel")
        if t["length"] > m["travel"]["z"]:
            errs.append(f"the part is longer than machine {m['id']}'s Z travel")
        if T.get("bore") and t["bore_diameter_min"] and tools[T["bore"]]["diameter"] > t["bore_diameter_min"] + 1e-6:
            errs.append(f"boring bar {T['bore']} needs a bore of at least D{tools[T['bore']]['diameter']:g}; the bore is D{t['bore_diameter_min']:g}")
        if T.get("drill") and t["bore_diameter_min"] and tools[T["drill"]]["diameter"] > t["bore_diameter_min"]:
            errs.append(f"drill {T['drill']} is larger than the bore D{t['bore_diameter_min']:g}")
        return errs
    setups = c.get("setups") or []
    if not 1 <= len(setups) <= 4 or setups[0] not in DIRS:
        return ["setups: the first is +z, +y or +x (a direction the part analysis covers)"]
    extra = [s for i, s in enumerate(setups[1:], 2) if not (i == 2 and s == OPPOSITE[setups[0]])]
    if any(s not in DIRS for s in extra) or len(set(setups)) != len(setups):
        return ["setups: after the first (and its opposite as the second), extra setups are +z, +y or +x, each once, for holes only"]
    a = f["mill_setups"][setups[0]]
    for role in ("rough", "finish", "face"):
        if not T.get(role):
            errs.append(f"choose a {role} tool")
    if errs:
        return errs
    rough, finish = tools[T["rough"]], tools[T["finish"]]
    rmin = a["inside_corner_min_radius"]
    if rmin is not None and finish["diameter"] / 2 > rmin + 1e-6:
        smaller = [t for t in tools.values() if t["type"] == "end_mill" and t["diameter"] / 2 <= rmin]
        if smaller:
            errs.append(f"finish tool {finish['id']} (R{finish['diameter'] / 2:g}) is bigger than the smallest inside corner R{rmin:g}: "
                        f"use an end mill of D{2 * rmin:g} or smaller")
    if finish["diameter"] > rough["diameter"]:
        errs.append("the finishing tool should not be bigger than the roughing tool")
    for t in (rough, finish):
        if t["overall_length"] - 20 < a["depth"] * 0.999:
            errs.append(f"tool {t['id']} (length {t['overall_length']:g} mm, ~20 mm in the holder) cannot reach the depth {a['depth']:g} mm")
    st = c.get("stock") or {}
    if not all(isinstance(st.get(k), (int, float)) and 0 <= st[k] <= 50 for k in ("side", "top", "bottom")):
        errs.append("stock: side, top and bottom allowances in mm (0-50)")
    size = a["size"]
    if size[0] + 2 * st.get("side", 0) > m["travel"]["x"] or size[1] + 2 * st.get("side", 0) > m["travel"]["y"]:
        errs.append(f"the stock does not fit machine {m['id']}'s X/Y travel")
    used = set()
    for hp in c.get("holes") or []:
        k = hp.get("setup", 1)
        if not isinstance(k, int) or not 1 <= k <= len(setups) or (k == 2 and setups[1] == OPPOSITE[setups[0]]):
            errs.append(f"hole {hp.get('key')!r}: its setup must be 1 or an extra setup's number (the turned-over setup makes no holes)")
            continue
        used.add(k)
        h = {x["key"]: x for x in f["mill_setups"][setups[k - 1]]["holes"]}.get(hp.get("key"))
        if not h:
            errs.append(f"hole {hp.get('key')!r} is not in the analysis of setup {k} ({setups[k - 1]})")
            continue
        if k > 1 and hp.get("action") == "mill":
            fits = [x for x in tools.values() if x["type"] == "end_mill" and x["diameter"] <= h["d"] - 0.5
                    and x["overall_length"] - 20 >= h["entry"] - h["bottom"]]
            if not fits:
                errs.append(f"hole {h['key']} (D{h['d']:g}, {h['entry'] - h['bottom']:g} deep) has no end mill small and long enough to mill it")
        if hp.get("action") == "drill":
            d = tools.get(hp.get("drill"))
            if not d or d["type"] != "drill" or abs(d["diameter"] - h["d"]) > 0.02:
                errs.append(f"hole {h['key']} is D{h['d']:g}: drill it with a drill of exactly that size, or mill it")
            elif not h["through"]:
                errs.append(f"hole {h['key']} is blind (flat bottom in the model): mill it")
        elif hp.get("action") == "tap":
            tp, d = tools.get(hp.get("tap")), tools.get(hp.get("drill"))
            if not tp or tp["type"] != "tap" or abs(tp["diameter"] - h["d"]) > 0.02:
                errs.append(f"hole {h['key']} (D{h['d']:g}) needs a tap of that nominal size")
            elif not d or abs(d["diameter"] - (tp["diameter"] - tp["pitch"])) > 0.05:
                errs.append(f"hole {h['key']}: the tap drill for {tp['name']} is D{tp['diameter'] - tp['pitch']:g}")
        elif hp.get("action") != "mill":
            errs.append(f"hole {h['key']}: action must be drill, tap or mill")
    for i, s in enumerate(setups[1:], 2):
        if s in extra and i not in used:
            errs.append(f"setup {i} ({s}) makes no holes: remove it")
    return list(dict.fromkeys(errs))


def brief(f: dict, material_id: str | None, pin: dict, machines: list[dict]) -> dict:
    """Everything the tool-selection agent decides from (facts only; it never sees coordinates it could copy into code)."""
    return {"part_name": pin["name"], "fixed_material": material_id, "drawing_material_text": pin["material_text"], "materials": db.materials(),
            "part": f, "machines": [{k: m.get(k) for k in ("id", "name", "kind", "axes", "travel", "max_rpm", "min_rpm", "max_feed", "tool_slots",
                                                           "tool_change", "canned_cycles")} for m in machines], **library()}


# ------------------------------------------------------------------ build the program
def _tool(t: dict, number: int, group: str, m: dict, override: dict | None, ae=None) -> dict:
    data = db.cutting(t, group)
    ov = {}
    if override and override.get("person"):                                   # a person's values: used as given (the machine's limits apply)
        ov = {k: float(v) for k, v in override.items() if k in ("vc", "fz", "rpm", "feed") and isinstance(v, (int, float)) and v > 0}
        ov["person"] = True
    elif override:                                                            # the AI's values, kept inside the table's range
        if isinstance(override.get("vc"), (int, float)):
            ov["vc"] = min(max(float(override["vc"]), 0.5 * data["vc"]), 1.1 * data["vc"])
        if isinstance(override.get("fz"), (int, float)) and t["type"] != "tap":
            ov["fz"] = min(max(float(override["fz"]), data["feed_min"]), data["feed_max"])
    out = {"tool": {**t, "number": number}, "data": data, "override": ov}
    if not (t["type"].startswith("turn") or t["type"] == "centre_drill"):
        out["cv"] = mill.cutting_values(t, data, m, ae=ae, override=ov)
    return out


def build(rid: str, part_id: str, machine_id: str | None = None, material_id: str | None = None, use_ai: bool = True,
          llm_name=None, choice: dict | None = None, progress=None) -> dict:
    """Plan, toolpaths, G-code and checks for one built part, run by the CAM orchestrator (tool-selection agent, CAM agent, checks);
    saved as a new draft. With no material given, the tool-selection agent (or the drawing's material text) decides it."""
    from .agents import CamOrchestrator
    if material_id:
        db.material(material_id)
    orch = CamOrchestrator(llm_name, progress)
    r = orch.run(rid, part_id, material_id=material_id, machine_id=machine_id, person_choice=choice, use_ai=use_ai)
    plan, choice, m = r["plan"], r["choice"], r["machine"]
    source = r["source"]
    saved = db.save_program(rid, part_id, r["pin"]["job_id"], m["id"], choice["material_id"], r["code"],
                            {"choice": choice, "source": source, "notes": r["notes"], "warnings": r["warnings"], "facts": _small(r["facts"]),
                             "process_log": orch.log,
                             "ops": [{k: op.get(k) for k in ("id", "setup", "kind", "title", "rpm", "feed", "vc", "fz", "enabled")} | {"tool": op["tool"]["name"],
                                      "tool_id": op["tool"]["id"], "number": op["tool"]["number"]} for op in plan["ops"]],
                             "setups": plan["setups"], "stock": plan.get("stock"), "stock_text": plan.get("stock_text"),
                             "safe_z": plan.get("safe_z"), "safe_x": plan.get("safe_x")},
                            note={"ai": "prepared", "rules": "prepared (rules)", "person": "your tool choices"}[source],
                            author="system" if source != "person" else "designer")
    return {"program": _public(saved), "check": r["check"]}


def _small(f: dict) -> dict:
    return {"size_mm": f["size_mm"], "turned": f["turned"], "mill_setups": {d: {k: v for k, v in a.items() if k != "floors"} for d, a in f["mill_setups"].items()}}


def _mill_plan(tri, f, c, m, group, warn) -> dict:
    tools = {t["id"]: t for t in db.tools()}
    st = {k: float(v) for k, v in c["stock"].items()}
    numbers = {}

    def num(tid):
        return numbers.setdefault(tid, len(numbers) + 1)
    ov = c.get("cutting") or {}
    T = c["tools"]
    rough = tools[T["rough"]]
    rdata = db.cutting(rough, group)
    ae = rdata["ae_per_d"] * rough["diameter"]
    ctx = {"stock": st, "allowance": float(c.get("allowance", 0.3)),
           "face": _tool(tools[T["face"]], num(T["face"]), group, m, ov.get(T["face"])),
           "rough": _tool(rough, num(T["rough"]), group, m, ov.get(T["rough"]), ae=ae),
           "finish": _tool(tools[T["finish"]], num(T["finish"]), group, m, ov.get(T["finish"]))}
    ctx["allowance"] = min(max(ctx["allowance"], 0.1), 1.0)
    ops, setups = [], []
    first = None
    for i, up in enumerate(c["setups"], 1):
        fr = mill.frame(tri, up)
        a = mill.analyse(tri, up) if up not in f["mill_setups"] else f["mill_setups"][up]
        flip = i == 2 and up == OPPOSITE[c["setups"][0]]
        decided = {} if flip else {h["key"]: h for h in c.get("holes") or [] if h.get("setup", 1) == i}
        if i > 1 and not flip:                                                # an extra setup: only the holes the first setups cannot reach
            ops_i = _hole_setup(a, decided, i, up, tools, num, group, m, ov, warn)
            setups.append({"id": i, "offset": m["work_offsets"][(i - 1) % len(m["work_offsets"])], "title": f"holes from {up}",
                           "note": f"clamp the part with its {up} side up; X0 Y0 = lower-left corner of the part, Z0 = its top on this side"})
            for op in ops_i:
                op["setup"] = i
            ops += ops_i
            continue
        drilled = []
        for h in a["holes"]:
            hp = decided.get(h["key"])
            if not hp or hp.get("action") not in ("drill", "tap"):
                continue
            item = {**h, "action": hp["action"], "setup": i, "drill": _tool(tools[hp["drill"]], num(hp["drill"]), group, m, ov.get(hp["drill"]))}
            if hp["action"] == "tap":
                item["tap"] = _tool(tools[hp["tap"]], num(hp["tap"]), group, m, None)
            drilled.append(item)
        if drilled and T.get("spot") in tools:
            ctx["spot"] = _tool(tools[T["spot"]], num(T["spot"]), group, m, ov.get(T["spot"]))
        ctx["holes"] = drilled
        s = {"id": i, "offset": m["work_offsets"][(i - 1) % len(m["work_offsets"])],
             "title": f"{'top' if i == 1 else 'turned over'} ({up} up)",
             "note": (f"X0 Y0 = lower-left corner of the part, Z0 = top of the part; stock {fr.size[0] + 2 * st['side']:.1f} x "
                      f"{fr.size[1] + 2 * st['side']:.1f} x {fr.H + st['top'] + st['bottom']:.1f} mm, {st['top']:g} mm above Z0"
                      if i == 1 else f"turn the part over about its {'X' if up[1] in 'zy' else 'Y'} axis, grip the finished sides (soft jaws); "
                                     f"X0 Y0 = lower-left corner, Z0 = top of the part (the skin of {st['bottom']:g} mm is above Z0)")}
        remaining = None
        if flip and first:
            remaining = _flipped(first, fr, st)
        sops, info = mill.plan_setup(fr, s, ctx, warn, remaining)
        if i == 1:
            first = (fr, info)
        for op in sops:
            op["setup"] = i
        ops += sops
        setups.append(s)
    for k, op in enumerate(ops, 1):
        op["id"] = k
    a0 = f["mill_setups"].get(c["setups"][0]) or mill.analyse(tri, c["setups"][0])
    size = a0["size"]
    if a0["sloped_area_mm2"] > 1:
        warn.append(f"{a0['sloped_area_mm2']:.0f} mm2 of sloped or curved faces are left in steps of the roughing levels: they need 3D "
                    "finishing with a ball end mill (not generated).")
    if a0["sharp_inside_corners"]:
        warn.append(f"{a0['sharp_inside_corners']} sharp inside corner(s): a milling tool leaves its own radius there "
                    f"(R{ctx['finish']['tool']['diameter'] / 2:g}).")
    top = st["top"]
    deepest = max([f["mill_setups"][d]["depth"] for d in c["setups"] if d in f["mill_setups"]] + [size[2]])
    return {"setups": setups, "ops": ops, "safe_z": top + mill.SAFE, "stock_text": f"{size[0] + 2 * st['side']:.1f} X {size[1] + 2 * st['side']:.1f} X "
            f"{size[2] + st['top'] + st['bottom']:.1f} MM BLOCK", "stock": {"x0": -st["side"], "x1": size[0] + st["side"], "y0": -st["side"],
                                                                             "y1": size[1] + st["side"], "top": top,
                                                                             "bottom": -deepest - st["bottom"]}}


def _hole_setup(a, decided, i, up, tools, num, group, m, ov, warn) -> list[dict]:
    """An extra setup that only makes holes: spot / drill / tap as chosen; holes to mill get circular passes with the biggest end mill that
    fits (centre-cutting plunge, then circles out to the wall, step by step down)."""
    drilled, milled = [], []
    for h in a["holes"]:
        hp = decided.get(h["key"])
        if not hp:
            continue
        if hp.get("action") in ("drill", "tap"):
            item = {**h, "action": hp["action"], "setup": i, "drill": _tool(tools[hp["drill"]], num(hp["drill"]), group, m, ov.get(hp["drill"]))}
            if hp["action"] == "tap":
                item["tap"] = _tool(tools[hp["tap"]], num(hp["tap"]), group, m, None)
            drilled.append(item)
        else:
            milled.append(h)
    ctx = {"spot": _tool(tools["sp10"], num("sp10"), group, m, ov.get("sp10")) if drilled and "sp10" in tools else None}
    ops = mill._hole_ops(drilled, ctx, 0.0, warn)
    for h in milled:
        depth = h["entry"] - h["bottom"]
        fits = sorted([x for x in tools.values() if x["type"] == "end_mill" and x["diameter"] <= h["d"] - 0.5 and x["overall_length"] - 20 >= depth],
                      key=lambda x: x["diameter"])
        if not fits:
            warn.append(f"Hole {h['key']} (D{h['d']:g}) from {up}: no end mill fits it; it is not made.")
            continue
        t = fits[-1]
        tl = _tool(t, num(t["id"]), group, m, ov.get(t["id"]))
        cv = tl["cv"]
        rr = h["d"] / 2 - t["diameter"] / 2                                   # tool-centre radius on the wall
        step = max(min(cv["ap"] or t["diameter"] / 4, t["flute_length"] * 0.8), 0.3)
        bottom = h["bottom"] - (0.5 if h["through"] else 0.0)
        mv = [{"t": "rapid", "x": h["x"], "y": h["y"]}, {"t": "rapid", "z": h["entry"] + 1}]
        z = h["entry"]
        while z > bottom + 1e-6:
            z = max(bottom, z - step)
            mv.append({"t": "feed", "x": h["x"], "y": h["y"], "z": z, "f": cv["plunge"]})
            r = min(rr, t["diameter"] * 0.4)
            while True:                                                       # circles from the centre out to the wall, climb (clockwise)
                mv += [{"t": "feed", "x": h["x"] + r, "y": h["y"], "f": cv["feed"]},
                       {"t": "arc", "cw": True, "x": h["x"] + r, "y": h["y"], "cx": h["x"], "cy": h["y"], "f": cv["feed"]}]
                if r >= rr - 1e-9:
                    break
                r = min(rr, r + t["diameter"] * 0.4)
            mv.append({"t": "feed", "x": h["x"], "y": h["y"], "f": cv["feed"]})
        mv.append({"t": "rapid", "z": mill.CLEAR})
        ops.append({"kind": "hole_mill", "title": f"Mill hole {h['key']} D{h['d']:g} from {up} ({depth:g} mm deep, circular passes)",
                    "tool": tl["tool"], **mill._speeds(cv), "moves": mv})
    return ops


def _flipped(first, fr2: mill.Frame, st: dict):
    """Material left after setup 1, seen in setup 2's frame (the part turned over): the gripping skin above Z0, the part's shadow below."""
    fr1, info = first
    g1, keep_at = info["grid"], info["keep_at"]
    H = fr1.H
    # setup 2 is the opposite direction: one of X / Y is mirrored (which one: compare the two frames' meshes)
    v1, v2 = fr1.tri.reshape(-1, 3), fr2.tri.reshape(-1, 3)
    i = int(np.argmax(np.abs(v1[:, 2])))
    mirror_x = abs(v2[i, 0] - (fr1.size[0] - v1[i, 0])) < abs(v2[i, 0] - v1[i, 0])

    cell = {}

    def remaining(z2, g2):
        if z2 > 1e-6:
            return g2.mask([np.array([[-st["side"], -st["side"]], [fr2.size[0] + st["side"], -st["side"]],
                                      [fr2.size[0] + st["side"], fr2.size[1] + st["side"]], [-st["side"], fr2.size[1] + st["side"]]])])
        z1 = -H - z2
        k1 = keep_at(z1 - 1e-6, holes=False)
        if cell.get("g2") is not g2:                                          # which setup-1 cell every setup-2 cell is: computed once
            ys, xs = np.mgrid[0:g2.h, 0:g2.w]
            p = np.c_[xs.ravel(), ys.ravel()] * g2.res + g2.lo
            p1 = np.c_[fr1.size[0] - p[:, 0], p[:, 1]] if mirror_x else np.c_[p[:, 0], fr1.size[1] - p[:, 1]]
            inside = (p1[:, 0] >= g1.lo[0]) & (p1[:, 1] >= g1.lo[1]) & (p1[:, 0] < g1.lo[0] + g1.w * g1.res) & (p1[:, 1] < g1.lo[1] + g1.h * g1.res)
            ij = np.round((p1[inside] - g1.lo) / g1.res).astype(int)
            cell.update(g2=g2, inside=inside, i=ij[:, 1].clip(0, g1.h - 1), j=ij[:, 0].clip(0, g1.w - 1))
        vals = np.zeros(g2.h * g2.w, np.uint8)
        vals[cell["inside"]] = k1[cell["i"], cell["j"]]
        return vals.reshape(g2.h, g2.w)
    return remaining


def _public(p: dict) -> dict:
    """What the Machining panel shows: the job, the machine, the tools with their speeds / feeds and the operations they do, the code."""
    plan = p.get("plan") or {}
    choice = plan.get("choice") or {}
    lathe_job = choice.get("process") == "lathe"
    lib = {t["id"]: t for t in db.tools()}
    tools = {}
    for op in plan.get("ops", []):
        row = tools.setdefault(op["tool_id"], {**(lib.get(op["tool_id"]) or {"id": op["tool_id"], "name": op["tool"]}), "number": op["number"],
                                               "ops": [], "speeds": [], "feeds": []})
        row["ops"].append(op["title"])
        speed = op.get("vc") if lathe_job and op.get("kind") not in ("drill", "centre") else op.get("rpm")
        if speed and speed not in row["speeds"]:
            row["speeds"].append(speed)
        if op.get("feed") and op["feed"] not in row["feeds"]:
            row["feeds"].append(op["feed"])
        row["speed_unit"] = "m/min (constant surface speed)" if lathe_job and op.get("kind") not in ("drill", "centre") else "rpm"
        row["feed_unit"] = "mm/rev" if lathe_job else "mm/min"
    try:
        machine = db.machine(p["machine_id"])
    except ValueError:
        machine = {"id": p["machine_id"], "name": p["machine_id"]}
    try:
        material = db.material(p["material_id"])
    except ValueError:
        material = {"id": p["material_id"], "name": p["material_id"], "iso_group": "?"}
    return {"result_id": p["result_id"], "part_id": p["part_id"], "version": p["version"], "status": p["status"], "approved_by": p["approved_by"],
            "created": p["created"], "code": p["code"], "process": choice.get("process"), "machine": machine, "material": material,
            "choice": choice, "reasons": choice.get("reasons", []), "notes": plan.get("notes", []), "warnings": plan.get("warnings", []),
            "tools": sorted(tools.values(), key=lambda r: r["number"]), "ops": plan.get("ops", []), "setups": plan.get("setups", []),
            "stock_text": plan.get("stock_text"), "process_log": plan.get("process_log", [])}


# ------------------------------------------------------------------ the person's side
def open_program(rid: str, part_id: str, version: int | None = None) -> dict:
    p = db.program(rid, part_id, version)
    if not p:
        return {"program": None, "versions": [], "machines": db.machines(), "materials": db.materials()}
    m = db.machine(p["machine_id"])
    return {"program": _public(p), "check": gcode.read(p["code"], m, p["plan"]), "versions": db.program_versions(rid, part_id),
            "machines": db.machines(), "materials": db.materials()}


def save_edit(rid: str, part_id: str, code: str, base_version: int, note: str = "") -> dict:
    """The person's edited code becomes a new draft version (an approved program edited goes back to draft)."""
    if not isinstance(code, str) or not code.strip() or len(code) > 2_000_000:
        raise ValueError("Send the program text (up to 2 MB)")
    base = db.program(rid, part_id, base_version)
    if not base:
        raise ValueError("No such program version")
    latest = db.program(rid, part_id)
    if latest["version"] != base_version:
        raise ValueError(f"Version {latest['version']} was saved after the one you edited: reload it first")
    plan = dict(base["plan"] or {})
    plan.pop("op_of_line", None)
    saved = db.save_program(rid, part_id, base["job_id"], base["machine_id"], base["material_id"], code.replace("\r\n", "\n"), plan,
                            note=note or "edited by a person", author="designer")
    m = db.machine(saved["machine_id"])
    return {"program": _public(saved), "check": gcode.read(saved["code"], m, saved["plan"])}


def approve(rid: str, part_id: str, version: int, who: str) -> dict:
    p = db.program(rid, part_id, version)
    if not p:
        raise ValueError("No such program version")
    report = gcode.read(p["code"], db.machine(p["machine_id"]), p["plan"])
    if report["errors"]:
        raise ValueError(f"{report['errors']} error(s) in the checks: fix them before approving")
    if not str(who).strip():
        raise ValueError("Say who approves the program")
    return {"program": _public(db.approve_program(rid, part_id, version, str(who).strip())), "check": report}


def download(rid: str, part_id: str, version: int) -> tuple[str, bytes]:
    p = db.program(rid, part_id, version)
    if not p:
        raise ValueError("No such program version")
    code = p["code"]
    if p["status"] != "approved":                                             # after the leading '%' line, when there is one
        lines = code.split("\n")
        at = 1 if lines and lines[0].strip() == "%" else 0
        code = "\n".join(lines[:at] + ["(DRAFT - NOT APPROVED - DO NOT RUN WITHOUT REVIEW)"] + lines[at:])
    return f"{part_id}-v{version}{'' if p['status'] == 'approved' else '-DRAFT'}.nc", code.encode("utf-8")
