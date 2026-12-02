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
import uuid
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


def analyse_job(rid: str, part_id: str, job_id: str, material_text: str = "", meta: dict | None = None) -> dict:
    """The first Fusion job: import the part, check it, read its features and list Fusion's machines, tools and materials, then stop
    (the document stays open). The recommendation is made from its result; the person confirms it; then confirm() builds."""
    return {"mode": "analyse", "part": part_id, "units": "mm", "model": f"{part_id}.step", "expect": meta or {}, "setups": [], "ops": [],
            "source": {"result_id": rid, "part_id": part_id, "job_id": job_id, "material_text": material_text}}


def plan_job(rid: str, part_id: str, job_id: str, material_id: str, machine_id: str, meta: dict | None = None, *, chosen: dict | None = None,
             fusion_machine_url: str | None = None, stock_material: str | None = None, reuse: str | None = None, tools: list | None = None,
             stock_box: list | None = None) -> dict:
    """A job that Fusion PLANS itself: the part, the person's material, the machine, the tool library and the cutting data go along;
    the add-in reads the part's features, plans (fusion_planner.plan), builds, generates and posts. The plan comes back with the G-code."""
    material, machine = db.material(material_id), db.machine(machine_id)
    tag = f"fusion-{int(time.time())}"
    return {"mode": "plan", "part": part_id, "units": "mm", "model": f"{part_id}.step", "material": material["name"],
            "inputs": {"material": material, "machine": machine, "tools": tools or db.tools(), "cutting": db.rows("SELECT * FROM cutting_data"),
                       "chosen": chosen or {}, "fusion_machine_url": fusion_machine_url, "stock_material": stock_material, "stock_box": stock_box},
            "reuse": reuse,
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
    name = f"{name}-{uuid.uuid4().hex[:6]}"                                   # two jobs in the same second never share a folder or a record
    d = INBOX / name
    d.mkdir(parents=True)
    (d / j["model"]).write_bytes(step)
    (d / "job.json").write_text(json.dumps(j, indent=1), encoding="utf-8")   # job.json last: the add-in starts on it
    if j.get("mode") == "analyse":
        src = j.get("source") or {}
        db.record_fusion_job(name, src.get("result_id"), src.get("part_id"), "analyse")
    return name


_IMPORT = threading.Lock()


def status(name: str) -> dict:
    out = _status(name)
    if out.get("state") in ("recommended", "done", "cancelled"):                # the record keeps how each job ended
        try:
            db.record_fusion_job(Path(name).name, None, None, "", state=out["state"] if not out.get("stopped") else "stopped")
        except Exception:                                                     # noqa: BLE001 - the record never breaks the page
            pass
    return out


def _status(name: str) -> dict:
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
    job = json.loads((d / "job.json").read_text(encoding="utf-8"))
    if job.get("mode") == "analyse" and out["state"] == "done":
        if out["stopped"] or not r.get("features"):
            return {**out, "stopped": out["stopped"] or "Fusion could not read the part"}
        return {**out, **_recommendation_stage(d, job, r)}
    if job.get("mode") == "plan" and out["state"] == "done" and not out["stopped"]:
        agent = _agent_stage(d, job, r)                                       # problems: the agent works on them in Fusion first
        if agent.get("state") == "fixing":
            return {**out, "state": "fixing", "problems": agent["problems"]}
        if agent:
            out["agent"] = agent
    nc = Path(r["nc"]) if r.get("nc") else None
    if out.get("agent", {}).get("nc") and Path(out["agent"]["nc"]).is_file():
        nc = Path(out["agent"]["nc"])                                         # the agent's program replaces the first one
    if nc and nc.is_file():
        out.update(_read_back(d, nc))
    elif out["state"] == "done" and not out["stopped"]:
        out["stopped"] = "Fusion wrote no G-code"
    return out


_RECOMMEND = threading.Lock()


def _recommendation_stage(d: Path, job: dict, r: dict) -> dict:
    """recommending (the agent is at work) | recommended (with the recommendation, the part and Fusion's catalog)."""
    rec = d / "recommendation.json"
    if rec.is_file():
        return {"state": "recommended", "recommendation": json.loads(rec.read_text(encoding="utf-8")), "features": r["features"],
                "catalog": r.get("catalog") or {}}
    with _RECOMMEND:
        running = d / "recommend.running"
        if not running.exists() and not rec.exists():
            running.write_text("1", encoding="utf-8")
            threading.Thread(target=_run_recommendation, args=(d, job, r), daemon=True).start()
    return {"state": "recommending"}


def _run_recommendation(d: Path, job: dict, r: dict) -> None:
    from app.agents import fusion_recommender
    try:
        out = fusion_recommender.recommend(r["features"], r.get("catalog") or {}, (job.get("source") or {}).get("material_text", ""))
    except Exception as ex:                                                   # never leave the page waiting forever
        out = {"error": f"no recommendation: {ex}"[:500]}
    (d / "recommendation.json").write_text(json.dumps(out, default=str), encoding="utf-8")
    db.record_fusion_job(d.name, (job.get("source") or {}).get("result_id"), (job.get("source") or {}).get("part_id"), "analyse",
                         catalog=r.get("catalog"), recommendation={k: v for k, v in out.items() if k != "pool"})
    (d / "recommend.running").unlink(missing_ok=True)


def confirm(name: str, choice: dict) -> str:
    """The person's confirmed choice (the recommendation, as is or changed) starts the build: a Fusion-planned job on the analysed
    document with exactly this machine, material, tools, Fusion machine and stock material. Returns the new job's folder name."""
    d = INBOX / Path(name).name
    if not (d / "job.json").is_file() or not (d / "recommendation.json").is_file():
        raise ValueError("No analysed Fusion job with a recommendation")
    job = json.loads((d / "job.json").read_text(encoding="utf-8"))
    src = job["source"]
    machine, material, tools, pool, box = _checked_choice(d, choice)
    step = (d / job["model"]).read_bytes()
    j = plan_job(src["result_id"], src["part_id"], src["job_id"], material["id"], machine["id"], job.get("expect"), chosen={"tools": tools},
                 fusion_machine_url=choice.get("fusion_machine_url") or None, stock_material=choice.get("stock_material") or None, reuse=d.name,
                 tools=pool, stock_box=box)
    j["confirmed"] = {k: choice.get(k) for k in ("machine_id", "material_id", "tools", "fusion_machine_url", "stock_material", "stock_box")}
    name = push_job(j, step, f"{src['part_id']}-build-{int(time.time())}")
    db.record_fusion_job(name, src["result_id"], src["part_id"], "plan", confirmed=j["confirmed"], analysed=d.name)
    return name


def _checked_choice(d: Path, choice: dict):
    """The person's choice checked against what the analyse job offered: the machine and material in the database, each tool in the
    recommendation's pool (Fusion's tools first), the Fusion machine and stock material in Fusion's lists, a stock box that holds the part."""
    rec = json.loads((d / "recommendation.json").read_text(encoding="utf-8"))
    r = json.loads((d / "result.json").read_text(encoding="utf-8"))
    machine, material = db.machine(str(choice.get("machine_id") or "")), db.material(str(choice.get("material_id") or ""))
    pool = rec.get("pool") or db.tools()
    lib = {t["id"]: t for t in pool}
    tools = {k: v for k, v in (choice.get("tools") or {}).items() if k in ("face", "rough", "finish") and v}
    for role, tid in tools.items():
        if tid not in lib:
            raise ValueError(f"No tool {tid!r} for {role} in this job's tool list")
    cat = r.get("catalog") or {}
    if choice.get("fusion_machine_url") and choice["fusion_machine_url"] not in {m.get("url") for m in cat.get("machines") or []}:
        raise ValueError("That Fusion machine is not in this Fusion's machine library")
    if choice.get("stock_material") and choice["stock_material"] not in (cat.get("materials") or []):
        raise ValueError("That stock material is not in this Fusion document")
    box = choice.get("stock_box")
    if box is not None:
        try:
            box = [round(float(v), 2) for v in box]
        except (TypeError, ValueError):
            raise ValueError("Give the stock as three sizes in mm: length, width, height") from None
        size = sorted((r.get("features") or {}).get("size") or [0, 0, 0])
        if len(box) != 3 or not all(0 < v <= 5000 for v in box) or any(b < s for b, s in zip(sorted(box), size)):
            raise ValueError(f"The stock must hold the part ({' x '.join(f'{v:g}' for v in size)} mm) and be under 5 m")
    return machine, material, tools, pool, box


def preview(name: str, choice: dict) -> dict:
    """The operations Fusion will make with this choice, before anything runs: the same planner the add-in runs, on the features Fusion
    read. Shown on the confirmation screen; nothing is sent to Fusion."""
    d = INBOX / Path(name).name
    if not (d / "recommendation.json").is_file():
        raise ValueError("No analysed Fusion job with a recommendation")
    machine, material, tools, pool, box = _checked_choice(d, choice)
    r = json.loads((d / "result.json").read_text(encoding="utf-8"))
    p = planner.plan(r["features"], {**material, "group": material["iso_group"]}, machine, pool, db.rows("SELECT * FROM cutting_data"),
                     {"tools": tools})
    return {"ops": [{k: o.get(k) for k in ("setup", "kind", "title", "tool", "tool_id", "rpm", "feed")} for o in p["ops"]],
            "setups": p.get("setups", []), "warnings": p.get("warnings", []), "notes": p.get("notes", []), "stock_box": box}


def problems_of(r: dict) -> list:
    """What the agent should look at: steps Fusion refused, Fusion's messages, operations without a valid toolpath, the plan's warnings."""
    out = [{"refused_step": x["step"], "error": (x.get("error") or "").strip().split("\n")[-1][:300]}
           for x in r.get("steps", []) if not x["ok"] and x.get("error") != "cancelled"]
    out += [{"fusion_message": m} for m in r.get("op_messages", [])]
    out += [{"no_valid_toolpath": o} for o in r.get("bad_ops", [])]
    out += [{"plan_warning": w} for w in (r.get("plan") or {}).get("warnings", [])]
    return out


_AGENT = threading.Lock()


def _agent_stage(d: Path, job: dict, r: dict) -> dict:
    """{} when there is nothing to fix; {"state": "fixing", ...} while the agent works; its outcome when it has finished."""
    done = d / "agent.json"
    if done.is_file():
        return json.loads(done.read_text(encoding="utf-8"))
    if os.getenv("FUSION_AGENT", "on").strip().lower() in ("off", "0", "false", "no"):
        return {}                                                             # switched off: the program comes back as Fusion made it
    probs = problems_of(r)
    if not probs:
        return {}
    with _AGENT:
        running = d / "agent.running"
        if not running.exists() and not done.exists():
            running.write_text("1", encoding="utf-8")
            threading.Thread(target=_run_agent, args=(d, job, probs), daemon=True).start()
    return {"state": "fixing", "problems": len(probs)}


def _run_agent(d: Path, job: dict, probs: list) -> None:
    from dataclasses import asdict
    from app.agents import fusion_agent
    try:
        out = fusion_agent.run_fix(d.name, probs, job["inputs"]["machine"], job["post"]["filename"] + "-ai",
                                   turning=job.get("process") == "turning")
        result = asdict(out)
    except Exception as ex:                                                   # never leave the job waiting forever
        result = {"status": "failed", "summary": str(ex)[:500], "actions": [], "nc": None}
    (d / "agent.json").write_text(json.dumps(result, default=str), encoding="utf-8")
    (d / "agent.running").unlink(missing_ok=True)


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
            plan = dict(result["plan"])
            agent = json.loads((d / "agent.json").read_text(encoding="utf-8")) if (d / "agent.json").is_file() else None
            if agent and agent.get("status") == "fixed":                      # what the agent changed travels with the program
                plan["notes"] = [*plan.get("notes", []), f"Fixed by the AI in Fusion: {agent.get('summary', '')}"]
                plan["agent_actions"] = agent.get("actions", [])
            saved = service.save_fusion_plan(src["result_id"], src["part_id"], src["job_id"], src["machine_id"], src["material_id"], code,
                                             plan, note=f"planned and posted by Fusion ({d.name})" + (", fixed by the AI" if agent and agent.get("status") == "fixed" else ""))
        else:
            saved = service.save_posted(src["result_id"], src["part_id"], int(src["version"]), code, note=f"posted by Fusion ({d.name})")
        info = {"version": saved["program"]["version"], "check": {"errors": saved["check"]["errors"], "warnings": saved["check"]["warnings"]}}
        mark.write_text(json.dumps(info), encoding="utf-8")
        return info


def list_jobs(limit: int = 15) -> list[dict]:
    """Recent Fusion jobs read from the inbox files only (no recommendation or agent is started by looking)."""
    out = []
    if not INBOX.is_dir():
        return out
    for d in sorted((p for p in INBOX.iterdir() if (p / "job.json").is_file()), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]:
        state = ("cancelled" if (d / "cancel").exists() and not (d / "result.json").exists() else "done" if (d / "result.json").exists()
                 else "running" if (d / "running").exists() else "waiting")
        try:
            mode = json.loads((d / "job.json").read_text(encoding="utf-8")).get("mode") or "job"
        except (OSError, ValueError):
            mode = "?"
        out.append({"name": d.name, "mode": mode, "state": state, "imported": (d / "imported.json").is_file(),
                    "agent": (d / "agent.json").is_file(), "modified": d.stat().st_mtime})
    return out


def bridge_status() -> dict:
    """Is the TealCam add-in listening? Its connection file, and whether its port answers."""
    import socket
    from app.integrations.fusion import fusion_bridge
    f = INBOX / fusion_bridge.FILE
    if not f.is_file():
        return {"connected": False, "detail": "the TealCam add-in is not running (no connection file)"}
    try:
        info = json.loads(f.read_text(encoding="utf-8"))
        with socket.create_connection(("127.0.0.1", int(info["port"])), timeout=0.4):
            pass
        return {"connected": True, "detail": f"listening on port {info['port']}"}
    except (OSError, ValueError, KeyError):
        return {"connected": False, "detail": "the add-in's connection file is stale: Fusion or the add-in has stopped"}


def cancel(name: str) -> dict:
    """Stop a job: the add-in will not start it, or stops before its next step (a step Fusion is computing finishes first)."""
    d = INBOX / Path(name).name
    if not (d / "job.json").is_file():
        raise ValueError("No such Fusion job")
    (d / "cancel").write_text("1", encoding="utf-8")
    return status(name)
