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
import time
import zipfile
from pathlib import Path

from app.db import cam as db

SCRIPT = Path(__file__).with_name("fusion_script.py")
# our operation kind -> Fusion strategy ids, best first (the script uses the first one this Fusion lists as compatible)
STRATEGY = {"face": ["face"], "rough": ["adaptive", "adaptive2d"], "finish": ["contour", "parallel", "scallop"],
            "spot": ["drill"], "drill": ["drill"], "tap": ["drill"]}
TYPE = {"end_mill": "flat end mill", "face_mill": "face mill", "drill": "drill", "spot_drill": "spot drill", "centre_drill": "spot drill",
        "tap": "tap right hand"}
BOX_POINT = "top 1"                                                           # WCS at the model's top corner = our X0 Y0 Z0


def job(p: dict, meta: dict | None = None) -> dict:
    """The Fusion job for one saved program row (db.program). `meta`: what SolidWorks says about the part (bbox_mm, volume_mm3), checked after the import."""
    plan = p.get("plan") or {}
    choice = plan.get("choice") or {}
    if choice.get("process") == "lathe":
        raise ValueError("Fusion export covers milling programs; this part is turned")
    lib = {t["id"]: t for t in db.tools()}
    st = choice.get("stock") or {}
    ops, groups = [], {}
    for op in plan.get("ops", []):
        if op["kind"] not in STRATEGY:
            continue
        t = lib.get(op["tool_id"]) or {}
        tool = {"number": op["number"], "name": op["tool"], "type": TYPE.get(t.get("type"), "flat end mill"), "diameter": t.get("diameter"),
                "flutes": t.get("flutes"), "flute_length": t.get("flute_length"), "overall_length": t.get("overall_length"),
                "corner_radius": t.get("corner_radius") or 0, "point_angle": t.get("point_angle")}
        item = {"setup": op["setup"], "kind": op["kind"], "title": op["title"], "strategies": STRATEGY[op["kind"]], "tool": tool,
                "rpm": op.get("rpm"), "feed": op.get("feed")}
        if op["kind"] in ("spot", "drill", "tap"):                            # one Fusion operation per tool and setup: it takes every hole of that size
            key = (op["setup"], op["kind"], op["tool_id"])
            if key in groups:
                groups[key]["title"] = f"{op['kind']} D{tool['diameter']:g}"
                continue
            item["hole_diameter"] = tool["diameter"] if op["kind"] != "tap" else None
            groups[key] = item
        ops.append(item)
    ups = choice.get("setups") or ["+z"]
    setups = [{"id": s["id"], "title": s["title"], "up": ups[min(s["id"], len(ups)) - 1], "wcs": s["offset"]} for s in plan.get("setups", [])]
    return {"part": plan.get("name") or p["part_id"], "units": "mm", "model": f"{p['part_id']}.step", "material": (plan.get("material") or ""),
            "stock": {"side": st.get("side", 2), "top": st.get("top", 1), "bottom": st.get("bottom", 0)},
            "wcs_box_point": BOX_POINT, "setups": setups, "ops": ops, "expect": meta or {},
            "post": {"vendor": "Autodesk", "match": "fanuc", "filename": f"{p['part_id']}-v{p['version']}"},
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


def status(name: str) -> dict:
    """waiting (add-in has not taken it) | running | done (result.json read) for a pushed job."""
    d = INBOX / Path(name).name
    if (d / "result.json").exists():
        r = json.loads((d / "result.json").read_text(encoding="utf-8"))
        return {"state": "done", "failed": [x["step"] for x in r.get("steps", []) if not x["ok"]] + (["fatal"] if r.get("fatal") else []),
                "nc": r.get("nc"), "bad_ops": r.get("bad_ops", []), "stopped": r.get("stopped")}
    return {"state": "running" if (d / "running").exists() else "waiting"}
