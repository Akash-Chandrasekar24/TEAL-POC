"""The main agent: it watches every stage of every part and steps in when something goes wrong.

Every stage change of every part is one row in a single state table (`stage_events`): the build flow reports through
server._save_batch, Fusion through db.cam.record_fusion_job, programs through save/approve_program. `watch(rid)` reads the
table and says, per drawing, where each part is and what looks wrong: a failed stage, the same failure again, a stage that
has not moved for too long.

`act(rid)` runs when a build run ends and when a Fusion job fails. It may only take the ALLOWED actions below, each at most
ACTION_BUDGET times per part and stage; past that it skips the part and asks the person. It never answers a doubt, never passes
a person's checkpoint (PEOPLE), never changes a check, a size, a speed or a feed: every action re-enters the normal flow.
"""
from __future__ import annotations

import os
import sqlite3
import threading
import time
from pathlib import Path

from app.core import config

# The pipeline, in order. (you) = a person's checkpoint the main agent may never skip.
STAGES = ["read", "review", "build_list", "ask_doubts", "build", "verify", "export_step", "fusion_analyse", "recommend",
          "configure", "generate_cam", "approve", "done"]
PEOPLE = {"review", "ask_doubts", "configure", "approve"}

# build-flow item status -> stage
_ITEM_STAGE = {"to_prepare": "build_list", "preparing": "build_list", "listed": "build_list", "list_failed": "build_list",
               "not_buildable": "build_list", "needs_answer": "ask_doubts", "queued": "build", "building": "build",
               "awaiting_review": "verify", "accepted": "export_step", "exporting": "export_step", "exported": "export_step"}
FAILED = {"list_failed", "not_buildable", "failed", "build_failed", "error"}          # "stopped" is a person's cancel: never retried
WAITING_FOR_PERSON = {"needs_answer", "waiting_for_answers", "awaiting_approval", "ready_for_approval", "recommended", "draft"}
STALL_AFTER = {"preparing": 600, "building": 1200, "queued": 1800, "exporting": 300, "waiting": 600, "placing": 900}   # seconds

_LOCK = threading.Lock()
_DB: dict = {}
_LAST: dict = {}                      # (rid, part, stage) -> last state written, so an unchanged save writes nothing


def db_path() -> Path:
    return Path(os.getenv("PIPELINE_DB") or config.PROJECT_ROOT / "storage" / "pipeline.sqlite")


def _con() -> sqlite3.Connection:
    path = db_path()
    with _LOCK:
        con = _DB.get(path)
        if con is None:
            path.parent.mkdir(parents=True, exist_ok=True)
            con = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
            con.row_factory = sqlite3.Row
            con.execute("CREATE TABLE IF NOT EXISTS stage_events (rid TEXT, part TEXT, stage TEXT, state TEXT, detail TEXT, at REAL)")
            con.execute("CREATE INDEX IF NOT EXISTS stage_events_rid ON stage_events (rid, at)")
            _DB[path] = con
        return con


def note(rid, part, stage: str, state: str, detail: str = "") -> bool:
    """One stage change (True when it is new). Never raises: watching must not break the flow it watches."""
    if not rid or not state:
        return False
    key = (rid, part or "", stage)
    try:
        with _LOCK:
            if _LAST.get(key) == (state, detail):
                return False
            _LAST[key] = (state, detail)
        _con().execute("INSERT INTO stage_events VALUES (?,?,?,?,?,?)", (rid, part or "", stage, state, (detail or "")[:600], time.time()))
        if state in FAILED and stage in ("fusion_analyse", "generate_cam"):
            kick(rid)                                                             # a Fusion job failed: the main agent steps in
        return True
    except Exception as ex:                                                       # noqa: BLE001
        print(f"supervisor could not record {rid}/{part} {stage} {state}: {type(ex).__name__}: {ex}")
        return False


def note_batch(rid: str, batch: dict) -> None:
    """What a saved build batch says: the drawing's phase and every part's status. A run that just ended is the main agent's cue."""
    ended = note(rid, "", "build", batch.get("phase") or "", batch.get("error") or "") and batch.get("phase") == "done"
    for item in batch.get("items") or []:
        status = item.get("status") or ""
        note(rid, item.get("part_id"), _ITEM_STAGE.get(status, "build"), status, item.get("detail") or "")
    asm = batch.get("assembly") or {}
    if asm.get("status"):
        note(rid, "assembly", "build", asm["status"], asm.get("detail") or "")
    if ended:
        kick(rid)                                                                 # after every part's row: it must see the whole run


def events(rid: str) -> list[dict]:
    return [dict(r) for r in _con().execute("SELECT * FROM stage_events WHERE rid=? ORDER BY at", (rid,)).fetchall()]


def watch(rid: str, now: float | None = None) -> dict:
    """The main agent's report for one drawing: each part's current stage, and the problems it would step in on."""
    now = now or time.time()
    every = events(rid)
    rows = [r for r in every if not r["stage"].startswith("act:")]
    actions = [{"part": r["part"], "stage": r["stage"][4:], "action": r["state"], "text": r["detail"], "at": r["at"]}
               for r in every if r["stage"].startswith("act:")]
    parts: dict = {}
    for r in rows:
        parts[r["part"]] = r                                                      # the latest row per part is where it is now
    problems = []
    for part, r in parts.items():
        who = part or "the drawing"
        if r["state"] in FAILED:
            fails = [x for x in rows if x["part"] == part and x["state"] in FAILED]
            same = sum(1 for x in fails if x["detail"] == r["detail"])
            problems.append({"part": part, "stage": r["stage"], "kind": "repeated" if same > 1 else "failed", "detail": r["detail"], "at": r["at"],
                             "text": f"{who}: {r['stage']} {r['state']}" + (f" {same} times with the same error" if same > 1 else "")
                                     + (f" ({r['detail'][:160]})" if r["detail"] else "")})
        elif r["state"] in STALL_AFTER and now - r["at"] > STALL_AFTER[r["state"]]:
            problems.append({"part": part, "stage": r["stage"], "kind": "stalled",
                             "text": f"{who}: {r['state']} for {int((now - r['at']) // 60)} min without a change"})
    waiting = [p or "the drawing" for p, r in parts.items() if r["state"] in WAITING_FOR_PERSON]
    last_act = {a["part"]: a for a in actions}
    asks = [a for p, a in last_act.items() if a["action"] in ("skip", "escalate", "fallback") and a["at"] >= parts.get(p, {"at": 0})["at"]]
    waiting += [a["part"] for a in asks if a["part"] not in waiting]
    named = {p: r for p, r in parts.items() if p and p != "assembly"}
    built = sum(1 for r in named.values() if STAGES.index(r["stage"]) >= STAGES.index("export_step") and r["state"] not in FAILED)
    lines = [f"{built} of {len(named)} parts built" if named else "no parts started yet"]
    busy = [a for p, a in last_act.items() if a["action"] in ("retry", "send_back") and a["at"] >= parts.get(p, {"at": 0})["at"]]
    handled = {a["part"] for a in asks + busy}
    lines += [p["text"] for p in problems if p["part"] not in handled]
    lines += [f"{a['part']}: {a['text']}" for a in asks]
    lines += [f"{a['part']}: {a['text']}" for a in busy]
    if waiting:
        lines.append("waiting for you: " + ", ".join(waiting))
    return {"result_id": rid, "parts": {p: {"stage": r["stage"], "state": r["state"], "detail": r["detail"], "at": r["at"]} for p, r in parts.items()},
            "problems": problems, "actions": actions, "waiting_for_you": waiting, "summary": "; ".join(lines), "acts": _acts(),
            "busy": bool(busy) and now - max(a["at"] for a in busy) < 1800}


# ---------------------------------------------------------------- step 2: the allowed actions
ALLOWED = ("retry", "send_back", "fallback", "skip", "escalate")
ACTION_BUDGET = 1                 # retries / send-backs per part and stage; the flow itself already built a failed part twice
FUSION_STAGES = {"fusion_analyse", "recommend", "configure", "generate_cam"}


def _acts() -> bool:
    return os.getenv("SUPERVISOR_ACTS", "1").strip() != "0"


def decide(p: dict, used: int) -> tuple[str, str]:
    """The main agent's choice for one problem. Only ALLOWED actions; never a person's checkpoint (doubts are not failures)."""
    fusion = p["stage"] in FUSION_STAGES
    if not p["part"] or p["part"] == "assembly":
        return "escalate", "the run itself failed: look at the error and start the build again"
    if used >= ACTION_BUDGET or p["kind"] == "repeated":
        return ("fallback", "Fusion keeps failing on this part: plan it without Fusion (shop database) on the Machining page") if fusion else \
            ("skip", "left out after a retry failed the same way: check this part's drawing reading or build list, then build again")
    if p["stage"] in ("build_list", "build"):
        return "send_back", "sent back to the CAD agent with the error, to correct its build list and build again"
    if p["stage"] == "fusion_analyse":
        return "retry", "the STEP sent to Fusion again"
    return "fallback", "Fusion could not make the program: plan it without Fusion (shop database) on the Machining page"


def _record(rid, part, stage, action, text) -> None:
    assert action in ALLOWED
    _con().execute("INSERT INTO stage_events VALUES (?,?,?,?,?,?)", (rid, part or "", "act:" + stage, action, text, time.time()))


def act(rid: str) -> list[tuple[str, str]]:
    """Step in on every failure not handled yet. Returns (part, action) pairs."""
    if not _acts():
        return []
    with _ACTING:                                                                 # two wake-ups at once must not act twice on one failure
        return _act(rid)


_ACTING = threading.Lock()                # ponytail: one lock for every drawing; per-drawing locks if several runs end at once often


def _act(rid: str) -> list[tuple[str, str]]:
    done = []
    for p in watch(rid)["problems"]:
        if p["kind"] == "stalled":
            continue                                                              # shown to the person; a stuck SolidWorks is not ours to kill
        fusion = p["stage"] in FUSION_STAGES                                     # the budget is per part, for its CAD stages and its Fusion stages
        acts = [r for r in events(rid) if r["part"] == p["part"] and r["stage"].startswith("act:") and (r["stage"][4:] in FUSION_STAGES) == fusion]
        if acts and acts[-1]["at"] >= p["at"]:
            continue                                                              # already acted on this failure
        action, text = decide(p, sum(1 for r in acts if r["state"] in ("retry", "send_back")))
        _record(rid, p["part"], p["stage"], action, text)
        done.append((p["part"], action))
        if action in ("retry", "send_back"):
            _do(rid, p)
    return done


def _do(rid: str, p: dict) -> None:
    """Carry out a retry / send-back through the normal flow (the same functions a person's button runs)."""
    from app import server
    pid = p["part"]
    if p["stage"] == "fusion_analyse":
        item = next(i for i in server.load_batch(rid)["items"] if i["part_id"] == pid)
        server._start_machining(rid, pid, item["job_id"])
        return

    def rebuild():                                                               # on the SolidWorks queue: one build at a time
        with server._BATCH_LOCK:
            batch = server.load_batch(rid)
            item = next(i for i in batch["items"] if i["part_id"] == pid)
            item.update(status="preparing", detail="the supervisor sent it back to the CAD agent: " + (p.get("detail") or "")[:200])
            batch["phase"] = "building"
            server._ACTIVE.add(batch["id"])
            server._save_batch(rid, batch)
        msg = ""
        try:
            msg = server._rebuild_part(rid, pid, p.get("detail") or p["text"], batch.get("llm"),
                                       question="SolidWorks could not build this part from your build list, or the checker refused the list. "
                                                "Change exactly what failed and keep every other item")
            server._finish_parts(rid)                                            # built now: its STEP, then Fusion, as for any built part
        except Exception as ex:                                                  # noqa: BLE001 - recorded on the part's row
            msg = f"{type(ex).__name__}: {ex}"
        finally:
            with server._BATCH_LOCK:
                batch = server.load_batch(rid)
                item = next(i for i in batch["items"] if i["part_id"] == pid)
                if item["status"] == "preparing":
                    item.update(status="build_failed", detail=f"after the supervisor's send-back: {msg}"[:600])
                batch["phase"] = "done"
                server._save_batch(rid, batch)
                server._ACTIVE.discard(batch["id"])
    server._BATCH_POOL.submit(rebuild)


def kick(rid: str) -> None:
    """Wake the main agent in the background; its mistakes never reach the flow."""
    if not _acts():
        return

    def run():
        try:
            act(rid)
        except Exception as ex:                                                  # noqa: BLE001
            print(f"supervisor on {rid}: {type(ex).__name__}: {ex}")
    threading.Thread(target=run, name="supervisor", daemon=True).start()


if __name__ == "__main__":                                                        # self-check on a throwaway table
    import tempfile
    os.environ["PIPELINE_DB"] = str(Path(tempfile.mkdtemp()) / "p.sqlite")
    note_batch("r1", {"phase": "building", "items": [{"part_id": "a", "status": "exported"}, {"part_id": "b", "status": "building"}]})
    note("r1", "b", "build", "failed", "revolve failed"); note("r1", "b", "build", "building"); note("r1", "b", "build", "failed", "revolve failed")
    note("r1", "c", "ask_doubts", "needs_answer")
    w = watch("r1")
    assert w["parts"]["a"]["stage"] == "export_step" and w["problems"][0]["kind"] == "repeated", w
    assert "1 of 3 parts built" in w["summary"] and "c" in w["waiting_for_you"], w["summary"]
    note("r1", "d", "build", "building")
    assert any(p["kind"] == "stalled" for p in watch("r1", now=time.time() + 3600)["problems"])
    print("ok:", w["summary"])

    # step 2: a first failure is sent back once; the next failure of the same part is skipped and asked; a doubt is never touched
    sent = []
    _do = lambda rid, p: sent.append(p["part"])                                  # noqa: E731 - no SolidWorks here
    kick = lambda rid: None                                                      # noqa: E731 - act() is called by hand below
    os.environ["PIPELINE_DB"] = str(Path(tempfile.mkdtemp()) / "p2.sqlite"); _LAST.clear()
    note("r2", "x", "build_list", "list_failed", "the list has no items"); note("r2", "y", "ask_doubts", "needs_answer")
    assert act("r2") == [("x", "send_back")] and sent == ["x"]
    assert act("r2") == []                                                       # already acted on this failure
    time.sleep(0.01); note("r2", "x", "build", "build_failed", "after the supervisor's send-back: refused")
    assert act("r2") == [("x", "skip")] and sent == ["x"]
    w = watch("r2")
    assert "x" in w["waiting_for_you"] and "y" in w["waiting_for_you"] and "left out" in w["summary"], w
    note("r2", "z", "fusion_analyse", "failed", "import failed"); time.sleep(0.01)
    assert ("z", "retry") in act("r2")
    note("r2", "z", "fusion_analyse", "waiting"); note("r2", "z", "fusion_analyse", "failed", "import failed again"); time.sleep(0.01)
    assert act("r2") == [("z", "fallback")]
    print("ok:", watch("r2")["summary"])
