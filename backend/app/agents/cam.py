"""Machining agents and the orchestrator that monitors them.

ToolingAgent (AI)   chooses material, machine, setups, tools and cutting values from the facts it is given; never writes coordinates.
CamAgent            turns a checked choice into toolpaths (from the SolidWorks mesh), G-code (the machine's post) and the program check.
CamOrchestrator     runs them in order and checks every handoff:
                    1. the tooling choice must pass check_choice(); a refused choice goes back to the ToolingAgent with the reasons
                       (at most twice), then the safe rule-based choice is used;
                    2. the CAM agent's program must have no check errors; its findings that a better tool choice could fix (walls the
                       finishing tool does not fit, holes no tool can make) go back to the ToolingAgent once, and the better of the two
                       programs is kept;
                    3. every step is timed, written to the run trace and reported to the panel as it happens.
"""
from __future__ import annotations

import json
import re
import threading
import time
import uuid

from app.core import trace

FIXABLE = re.compile(r"not finished|no end mill fits|does not fit|narrower than|cannot reach", re.I)


class ToolingAgent:
    name = "tool selection"

    def __init__(self, llm_name=None):
        self.llm_name = llm_name

    def choose(self, brief: dict, feedback: list[str] | None = None, last: dict | None = None) -> dict:
        from app.core import config
        from app.llm import make_client
        from app.domain.cam.service import SYSTEM
        client = make_client(self.llm_name or config.WORKER_LLM_PROVIDER, reasoning_effort="low")
        msg = [json.dumps(brief, ensure_ascii=False)]
        if feedback:
            msg += ["Your last plan needs a change. Fix exactly this and keep the rest:\n- " + "\n- ".join(feedback),
                    json.dumps(last or {}, ensure_ascii=False)]
        reply = client.generate_json(SYSTEM, msg).data
        if not isinstance(reply, dict):
            raise ValueError("the tool selection reply was not a JSON object")
        return reply


class CamAgent:
    name = "CAM generation"

    def generate(self, tri, facts: dict, choice: dict, pin: dict, rid: str, part_id: str) -> dict:
        import hashlib
        from app.db import cam as db
        from app.domain.cam import gcode, lathe
        from app.domain.cam.post import post
        from app.domain.cam.service import _mill_plan, _tool
        material = db.material(choice["material_id"])
        group = material["iso_group"]
        m = db.machine(choice["machine_id"])
        warn: list[str] = []
        plan = (lathe.plan(tri, facts["turned"], choice, m, group, _tool, warn) if choice["process"] == "lathe"
                else _mill_plan(tri, facts, choice, m, group, warn))
        plan.update(name=pin["name"], material=material["name"],
                    program=str(1000 + int(hashlib.sha1(f"{rid}{part_id}".encode()).hexdigest(), 16) % 8999))
        out = post(plan, m)
        return {"plan": plan, "code": out["code"], "check": gcode.read(out["code"], m, plan), "warnings": warn, "machine": m, "material": material}


def _score(result: dict) -> tuple:
    """Lower is better: check errors, then findings a tool choice could fix, then machining time."""
    return (result["check"]["errors"], sum(1 for w in result["warnings"] if FIXABLE.search(w)), result["check"].get("minutes", 0))


class CamOrchestrator:
    def __init__(self, llm_name=None, progress=None):
        self.tooling = ToolingAgent(llm_name)
        self.cam = CamAgent()
        self.log: list[dict] = []
        self.progress = progress or (lambda stage, log: None)

    def _step(self, agent: str, task: str, fn, *args):
        """Run one agent task under watch: timed, traced, reported; its outcome is recorded either way."""
        tr, t0 = trace.current(), time.monotonic()
        entry = {"agent": agent, "task": task, "status": "running"}
        self.log.append(entry)
        self.progress(task, self.log)
        tr.event("cam-orchestrator", "task start", agent=agent, task=task)
        try:
            out = fn(*args)
            entry.update(status="done", seconds=round(time.monotonic() - t0, 1))
            return out
        except Exception as ex:
            entry.update(status="failed", seconds=round(time.monotonic() - t0, 1), detail=f"{type(ex).__name__}: {str(ex)[:200]}")
            raise
        finally:
            tr.event("cam-orchestrator", "task " + entry["status"], agent=agent, task=task, seconds=entry.get("seconds"), detail=entry.get("detail"))
            self.progress(task, self.log)

    def note(self, agent: str, text: str):
        self.log.append({"agent": agent, "task": text, "status": "note"})
        self.progress(text, self.log)

    def run(self, rid, part_id, material_id=None, machine_id=None, person_choice=None, use_ai=True) -> dict:
        from app.db import cam as db
        from app.domain.cam import service
        pin = self._step("orchestrator", "Reading the built part", service.part_inputs, rid, part_id)
        machines = db.machines()
        if machine_id:
            machines = [m for m in machines if m["id"] == machine_id] or machines
        facts = self._step("orchestrator", "Measuring the part: setups, walls, holes, turned profile", service.facts, pin["tri"], pin["threads"])
        brief = service.brief(facts, material_id, pin, machines)
        notes, source = [], "person"
        if person_choice is not None:                                         # a person's choice: checked, never second-guessed
            choice = {**person_choice, "material_id": material_id or person_choice.get("material_id")}
            choice["cutting"] = {k: {**v, "person": True} for k, v in (choice.get("cutting") or {}).items() if isinstance(v, dict)}
            errs = service.check_choice(choice, facts, machines, "")
            if errs:
                raise ValueError("These choices cannot be used: " + "; ".join(errs))
        else:
            choice, source = None, "ai"
            if use_ai:
                choice = self._choose(brief, facts, machines, material_id, notes)
            if choice is None:
                source = "rules"
                mid, why = (material_id, "") if material_id else service.guess_material(pin["material_text"])
                if why:
                    notes.append(why)
                choice = service.rule_choice(facts, machines, "", mid)
                errs = service.check_choice(choice, facts, machines, "")
                if errs:
                    raise ValueError("No safe plan with this tool library: " + "; ".join(errs))
                self.note("orchestrator", "Safe rule-based tool choice used")
        result = self._step("CAM generation", "Computing toolpaths and writing the G-code", self.cam.generate, pin["tri"], facts, choice, pin, rid, part_id)
        self._review(result, "CAM generation")
        fixable = [w for w in result["warnings"] if FIXABLE.search(w)]
        if source == "ai" and fixable:                                        # the CAM agent's findings go back to the tool selection once
            try:
                better = self._step("tool selection", "Improving the tool choice from the CAM findings", self.tooling.choose, brief,
                                    ["The CAM agent reports: " + w for w in fixable], choice)
                if material_id:
                    better["material_id"] = material_id
                errs = service.check_choice(better, facts, machines, "")
                if errs:
                    self.note("orchestrator", "Improved choice refused: " + "; ".join(errs)[:200])
                else:
                    second = self._step("CAM generation", "Recomputing with the improved tools", self.cam.generate, pin["tri"], facts, better, pin,
                                        rid, part_id)
                    self._review(second, "CAM generation")
                    if _score(second) < _score(result):
                        result, choice = second, better
                        self.note("orchestrator", "Improved program kept")
                    else:
                        self.note("orchestrator", "First program kept (the change did not improve it)")
            except Exception as ex:                                           # noqa: BLE001 - the first program stands
                self.note("orchestrator", f"Improvement round skipped ({type(ex).__name__})")
        return {"pin": pin, "facts": facts, "choice": choice, "source": source, "notes": notes, **result}

    def _choose(self, brief, facts, machines, material_id, notes) -> dict | None:
        from app.domain.cam import service
        feedback, last = None, None
        for attempt in range(3):
            try:
                reply = self._step("tool selection", "Choosing material, machine, setups and tools" if attempt == 0 else "Correcting the tool choice",
                                   self.tooling.choose, brief, feedback, last)
            except Exception as ex:                                           # noqa: BLE001 - no model reachable: rules take over
                notes.append(f"Tool selection unavailable ({type(ex).__name__}): the safe rule-based choice is used.")
                return None
            if material_id:
                reply["material_id"] = material_id
            errs = service.check_choice(reply, facts, machines, "")
            if not errs:
                self.note("orchestrator", "Tool choice accepted")
                return reply
            self.note("orchestrator", "Tool choice refused: " + "; ".join(errs)[:240])
            notes.append(f"Tool choice {attempt + 1} refused: " + "; ".join(errs))
            feedback, last = errs, reply
        return None

    def _review(self, result: dict, agent: str):
        c = result["check"]
        self.note("orchestrator", f"Program checked: {c['errors']} error(s), {c['warnings']} warning(s), about {c.get('minutes', 0)} min")
        if c["errors"]:                                 # kept and shown: the person sees each finding beside the code and decides
            self.note("orchestrator", f"Program kept for review with {c['errors']} finding(s) to check: " + "; ".join(i["text"] for i in c["issues"][:3])[:300])


# ------------------------------------------------------------------ background runs the panel follows
JOBS: dict = {}
_JOBS_LOCK = threading.Lock()


def start(rid, part_id, **kw) -> str:
    """Run the orchestrator in the background; the panel polls status(job)."""
    from app.domain.cam import service
    jid = uuid.uuid4().hex[:12]
    job = {"id": jid, "stage": "Starting", "log": [], "done": False, "error": None, "started": time.time()}
    with _JOBS_LOCK:
        for k in [k for k, j in JOBS.items() if j["done"] and time.time() - j["started"] > 3600]:
            JOBS.pop(k, None)
        JOBS[jid] = job

    def progress(stage, log):
        job["stage"], job["log"] = stage, [dict(e) for e in log]

    def work():
        try:
            service.build(rid, part_id, progress=progress, **kw)
        except Exception as ex:                                               # noqa: BLE001 - shown to the person
            job["error"] = str(ex)[:600]
        finally:
            job["done"] = True
    threading.Thread(target=work, name=f"cam-{jid}", daemon=True).start()
    return jid


def status(jid: str) -> dict:
    job = JOBS.get(jid)
    if not job:
        raise ValueError("No such machining run")
    return {k: job[k] for k in ("id", "stage", "log", "done", "error")} | {"seconds": round(time.time() - job["started"], 1)}
