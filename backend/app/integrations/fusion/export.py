"""Fusion CAM export: our saved program (setups, stock, tools, operations) as job.json, plus the script that Fusion runs on it.

The AI's choices and our checks stay as they are; Fusion's own engine makes the toolpaths and its post writes the G-code.
Nothing here needs Fusion: the script (fusion_script.py) runs inside Fusion's Scripts and Add-ins, reads job.json next to it,
and writes result.json (what worked, what did not) beside the NC file. Strategy ids and parameter names follow Autodesk's
Basic Milling sample; the script tries each candidate and reports the ones this Fusion does not accept.
"""
from __future__ import annotations

import io
import json
import os
import threading
import time
import zipfile
from pathlib import Path

from app.db import cam as db

SCRIPT = Path(__file__).with_name("fusion_script.py")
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
BOX_POINT = "top 1"                                                           # WCS at the model's top corner = our X0 Y0 Z0
OLD_PROGRAM = "prepare the program again: it was saved before operations kept their holes and cycles"


def job(p: dict, meta: dict | None = None) -> dict:
    """The Fusion job for one saved program row (db.program). `meta`: what SolidWorks says about the part (bbox_mm, volume_mm3), checked
    after the import. Every operation either becomes a Fusion operation or is listed in `skipped` with the reason: none is dropped."""
    plan = p.get("plan") or {}
    choice = plan.get("choice") or {}
    turning = choice.get("process") == "lathe"
    table = TURN if turning else MILL
    lib = {t["id"]: t for t in db.tools()}
    st = choice.get("stock") or {}
    ops, groups, skipped = [], {}, []
    for op in plan.get("ops", []):
        if op.get("enabled") is False:
            continue
        if op["kind"] not in table:
            skipped.append({"title": op["title"], "why": f"no Fusion strategy for '{op['kind']}' operations yet"})
            continue
        t = {**(lib.get(op["tool_id"]) or {}), **(op.get("tool_geo") or {})}
        tool = {"number": op["number"], "name": op["tool"], "type": TYPE.get(t.get("type"), "flat end mill"), "diameter": t.get("diameter"),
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
        axis = ((plan.get("facts") or {}).get("turned") or {}).get("axis") or "z"
        setups = [{"id": s["id"], "title": s["title"], "up": f"+{axis}", "wcs": s["offset"]} for s in plan.get("setups", [])]
    else:
        setups = [{"id": s["id"], "title": s["title"], "up": ups[min(s["id"], len(ups)) - 1], "wcs": s["offset"]} for s in plan.get("setups", [])]
    return {"part": plan.get("name") or p["part_id"], "units": "mm", "model": f"{p['part_id']}.step", "material": (plan.get("material") or ""),
            "process": "turning" if turning else "milling",
            "stock": {"side": st.get("side", 2), "top": st.get("top", 1), "bottom": st.get("bottom", 0)},
            "wcs_box_point": BOX_POINT, "setups": setups, "ops": ops, "skipped": skipped, "expect": meta or {},
            "source": {"result_id": p.get("result_id"), "part_id": p["part_id"], "version": p["version"]},
            "post": {"vendor": "Autodesk", "match": "fanuc", "filename": f"{p['part_id']}-v{p['version']}",
                     "capability": "turning" if turning else "milling"},
            "our_program": f"{p['part_id']}-v{p['version']}.nc"}


def package(p: dict, step: bytes | None = None, meta: dict | None = None) -> tuple[str, bytes]:
    """job.json + the script (+ the part's STEP when it is exported) as one zip; unzip it anywhere and run run_in_fusion.py from Fusion."""
    j = job(p, meta)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("job.json", json.dumps(j, indent=1))
        z.writestr("run_in_fusion.py", SCRIPT.read_text(encoding="utf-8"))
        z.writestr("README.txt", "In Fusion: Utilities > Add-Ins > Scripts and Add-Ins > + (Create or add existing script) > pick this folder > Run.\n"
                                 "Put the part's STEP file here as " + j["model"] + " first. The NC file and result.json are written here.\n"
                                 "Open result.json afterwards: it lists every step that worked and every one Fusion refused.\n")
        if step:
            z.writestr(j["model"], step)
    return f"{p['part_id']}-v{p['version']}-fusion.zip", buf.getvalue()


INBOX = Path(os.getenv("FUSION_INBOX") or Path.home() / "FusionInbox")       # the folder the Fusion add-in (fusion_addin.py) watches


def push(p: dict, step: bytes | None, meta: dict | None = None) -> str:
    """Drop the job and the part's STEP into the inbox; the add-in picks it up. Returns the job's folder name."""
    if not step:
        raise ValueError("Export the part from SolidWorks first: the STEP file is what Fusion machines")
    j = job(p, meta)
    name = f"{p['part_id']}-v{p['version']}-{int(time.time())}"
    d = INBOX / name
    d.mkdir(parents=True)
    (d / j["model"]).write_bytes(step)
    (d / "job.json").write_text(json.dumps(j, indent=1), encoding="utf-8")   # job.json last: the add-in starts on it
    return name


_IMPORT = threading.Lock()


def status(name: str) -> dict:
    """waiting (the add-in has not taken it) | running | cancelled | done. When done, the G-code Fusion posted comes back once as a new
    program version (checked against the machine like any other; download and approval as usual)."""
    d = INBOX / Path(name).name
    if not (d / "job.json").is_file():
        raise ValueError("No such Fusion job")
    if not (d / "result.json").exists():
        if (d / "cancel").exists():
            return {"state": "cancelled"}
        return {"state": "running" if (d / "running").exists() else "waiting"}
    r = json.loads((d / "result.json").read_text(encoding="utf-8"))
    out = {"state": "cancelled" if r.get("cancelled") else "done",
           "failed": [{"step": x["step"], "error": (x.get("error") or "")[-300:]} for x in r.get("steps", []) if not x["ok"]]
           + ([{"step": "fatal", "error": str(r["fatal"])[-300:]}] if r.get("fatal") else []),
           "skipped": r.get("skipped", []), "bad_ops": r.get("bad_ops", []), "op_messages": r.get("op_messages", []),
           "recognized": {k: r[k] for k in ("holes_recognized", "pockets_recognized") if k in r}, "stopped": r.get("stopped")}
    nc = Path(r["nc"]) if r.get("nc") else None
    if nc and nc.is_file():
        out.update(_read_back(d, nc))
    elif out["state"] == "done" and not out["stopped"]:
        out["stopped"] = "Fusion wrote no G-code"
    return out


def _read_back(d: Path, nc: Path) -> dict:
    with _IMPORT:                                                             # the page asks every 2 s: import once
        mark = d / "imported.json"
        if mark.is_file():
            return json.loads(mark.read_text(encoding="utf-8"))
        src = json.loads((d / "job.json").read_text(encoding="utf-8")).get("source") or {}
        if not src.get("result_id"):
            return {"version": None, "read_back": "the job does not say which program it came from"}
        from app.domain.cam import service
        saved = service.save_posted(src["result_id"], src["part_id"], int(src["version"]), nc.read_text(encoding="utf-8", errors="replace"),
                                    note=f"posted by Fusion ({d.name})")
        info = {"version": saved["program"]["version"], "check": {"errors": saved["check"]["errors"], "warnings": saved["check"]["warnings"]}}
        mark.write_text(json.dumps(info), encoding="utf-8")
        return info


def cancel(name: str) -> dict:
    """Stop a job: the add-in will not start it, or stops before its next step (a step Fusion is computing finishes first)."""
    d = INBOX / Path(name).name
    if not (d / "job.json").is_file():
        raise ValueError("No such Fusion job")
    (d / "cancel").write_text("1", encoding="utf-8")
    return status(name)
