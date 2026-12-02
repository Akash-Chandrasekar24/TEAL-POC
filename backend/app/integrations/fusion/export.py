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
from app.integrations.fusion import fusion_planner as planner

SCRIPT = Path(__file__).with_name("fusion_script.py")
BOX_POINT = "top 1"                                                           # WCS at the model's top corner = our X0 Y0 Z0


def job(p: dict, meta: dict | None = None) -> dict:
    """The Fusion job for one saved program row (db.program): the app's plan, carried out by Fusion. `meta`: what SolidWorks says about
    the part (bbox_mm, volume_mm3), checked after the import. Every operation either becomes a Fusion operation or is listed in `skipped`."""
    plan = p.get("plan") or {}
    out = planner.to_fusion(plan, {t["id"]: t for t in db.tools()})
    return {"part": plan.get("name") or p["part_id"], "units": "mm", "model": f"{p['part_id']}.step", "material": (plan.get("material") or ""),
            **out, "wcs_box_point": BOX_POINT, "expect": meta or {},
            "source": {"result_id": p.get("result_id"), "part_id": p["part_id"], "version": p["version"]},
            "post": _post(p["part_id"], f"v{p['version']}", out["process"]), "our_program": f"{p['part_id']}-v{p['version']}.nc"}


def plan_job(rid: str, part_id: str, job_id: str, material_id: str, machine_id: str, meta: dict | None = None) -> dict:
    """A job that Fusion PLANS itself: the part, the person's material, the machine, the tool library and the cutting data go along;
    the add-in reads the part's features, plans (fusion_planner.plan), builds, generates and posts. The plan comes back with the G-code."""
    material, machine = db.material(material_id), db.machine(machine_id)
    tag = f"fusion-{int(time.time())}"
    return {"mode": "plan", "part": part_id, "units": "mm", "model": f"{part_id}.step", "material": material["name"],
            "inputs": {"material": material, "machine": machine, "tools": db.tools(), "cutting": db.rows("SELECT * FROM cutting_data")},
            "process": None, "setups": [], "ops": [], "skipped": [], "stock": {}, "wcs_box_point": BOX_POINT, "expect": meta or {},
            "source": {"result_id": rid, "part_id": part_id, "job_id": job_id, "material_id": material_id, "machine_id": machine_id},
            "post": _post(part_id, tag, None)}


def _post(part_id: str, tag: str, process: str | None) -> dict:
    return {"vendor": "Autodesk", "match": "fanuc", "filename": f"{part_id}-{tag}", "capability": "turning" if process == "turning" else "milling"}


def package(p: dict, step: bytes | None = None, meta: dict | None = None) -> tuple[str, bytes]:
    """job.json + the script (+ the part's STEP when it is exported) as one zip; unzip it anywhere and run run_in_fusion.py from Fusion."""
    j = job(p, meta)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("job.json", json.dumps(j, indent=1))
        z.writestr("run_in_fusion.py", SCRIPT.read_text(encoding="utf-8"))
        z.writestr("fusion_planner.py", SCRIPT.with_name("fusion_planner.py").read_text(encoding="utf-8"))
        z.writestr("README.txt", "In Fusion: Utilities > Add-Ins > Scripts and Add-Ins > + (Create or add existing script) > pick this folder > Run.\n"
                                 "Put the part's STEP file here as " + j["model"] + " first. The NC file and result.json are written here.\n"
                                 "Open result.json afterwards: it lists every step that worked and every one Fusion refused.\n")
        if step:
            z.writestr(j["model"], step)
    return f"{p['part_id']}-v{p['version']}-fusion.zip", buf.getvalue()


INBOX = Path(os.getenv("FUSION_INBOX") or Path.home() / "FusionInbox")       # the folder the Fusion add-in (fusion_addin.py) watches


def push(p: dict, step: bytes | None, meta: dict | None = None) -> str:
    """Drop the job and the part's STEP into the inbox; the add-in picks it up. Returns the job's folder name."""
    return push_job(job(p, meta), step, f"{p['part_id']}-v{p['version']}-{int(time.time())}")


def push_job(j: dict, step: bytes | None, name: str) -> str:
    """Write one job (job.json + the part's STEP) into the inbox; returns its folder name."""
    if not step:
        raise ValueError("Export the part from SolidWorks first: the STEP file is what Fusion machines")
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
        job = json.loads((d / "job.json").read_text(encoding="utf-8"))
        src = job.get("source") or {}
        if not src.get("result_id"):
            return {"version": None, "read_back": "the job does not say which program it came from"}
        from app.domain.cam import service
        code = nc.read_text(encoding="utf-8", errors="replace")
        if job.get("mode") == "plan":                                         # Fusion made the plan: it comes back with the code
            result = json.loads((d / "result.json").read_text(encoding="utf-8"))
            if not result.get("plan"):
                return {"version": None, "read_back": "Fusion posted code but sent no plan"}
            saved = service.save_fusion_plan(src["result_id"], src["part_id"], src["job_id"], src["machine_id"], src["material_id"], code,
                                             result["plan"], note=f"planned and posted by Fusion ({d.name})")
        else:
            saved = service.save_posted(src["result_id"], src["part_id"], int(src["version"]), code, note=f"posted by Fusion ({d.name})")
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
