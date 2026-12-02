"""Fusion add-in: watches the inbox folder and runs every job that appears there (job.json without result.json), so the app can
send a part to Fusion without anyone opening a script. Install with backend/scripts/install_fusion_addin.py (it makes the TealCam
add-in folder: TealCam.py = this file, its manifest, and fusion_script.py), then in Fusion: Utilities > Add-Ins > TealCam > Run
(tick Run on Startup). Inbox: %USERPROFILE%/FusionInbox, or FUSION_INBOX.

fusion_planner.py (the machining plan) and fusion_script.py (building it in Fusion) are reloaded before every job: install newer ones
and the next job uses them, without restarting Fusion.
A job with a `cancel` file is never started (the app's Cancel button writes it).
The add-in also serves the CAM tools (fusion_tools.py) to the Fusion MCP server through fusion_bridge (127.0.0.1, a token), each call
run on Fusion's main thread."""
import importlib
import json
import os
import sys
import threading
import traceback
from pathlib import Path

import adsk.core

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:                                                    # fusion_script.py sits beside this file
    sys.path.insert(0, HERE)
import fusion_bridge  # noqa: E402
import fusion_planner  # noqa: E402
import fusion_script  # noqa: E402
import fusion_tools  # noqa: E402

INBOX = Path(os.getenv("FUSION_INBOX") or Path.home() / "FusionInbox")
EVENT = "TealCamJob"
TOOL_EVENT = "TealCamTool"
_stop = threading.Event()
_keep = []
_calls = []                                                                 # MCP tool calls waiting for Fusion's main thread
_bridge = None


def _on_main_thread(tool, args):
    """The bridge's dispatch: queue the call, wake Fusion's main thread (fireCustomEvent is thread-safe), wait for the result."""
    item = {"tool": tool, "args": args, "done": threading.Event(), "out": None}
    _calls.append(item)
    adsk.core.Application.get().fireCustomEvent(TOOL_EVENT)
    if not item["done"].wait(fusion_bridge.TIMEOUT_S):
        return {"error": f"Fusion did not answer {tool} within {fusion_bridge.TIMEOUT_S:.0f} s (busy with a job?)"}
    return item["out"]


class _ToolHandler(adsk.core.CustomEventHandler):
    def notify(self, args):
        global fusion_tools
        while _calls:
            item = _calls.pop(0)
            try:
                fusion_tools = importlib.reload(fusion_tools)                   # the newest installed tools
                item["out"] = fusion_tools.call(item["tool"], item["args"])
            except Exception as ex:
                item["out"] = {"error": f"{type(ex).__name__}: {ex}"}
            finally:
                item["done"].set()


def _waiting(job: Path) -> bool:
    d = job.parent
    return not any((d / n).exists() for n in ("result.json", "running", "cancel"))


class _Handler(adsk.core.CustomEventHandler):
    def notify(self, args):
        global fusion_script, fusion_planner
        for job in sorted(INBOX.glob("*/job.json")):
            if not _waiting(job):
                continue
            d = job.parent
            (d / "running").write_text("1")
            try:
                fusion_planner = importlib.reload(fusion_planner)           # the newest installed planner and script, every job
                fusion_script = importlib.reload(fusion_script)
                fusion_script.run_job(str(d), quiet=True)                   # result.json is written even when steps fail
            except Exception:
                (d / "result.json").write_text(json.dumps({"fatal": traceback.format_exc(limit=3), "steps": []}), encoding="utf-8")
            finally:
                (d / "running").unlink(missing_ok=True)


def _poll(app):
    while not _stop.wait(3):                                                # fireCustomEvent is the thread-safe way into Fusion's UI thread
        if any(_waiting(j) for j in INBOX.glob("*/job.json")):
            app.fireCustomEvent(EVENT)


def run(context):
    app = adsk.core.Application.get()
    INBOX.mkdir(parents=True, exist_ok=True)
    ev = app.registerCustomEvent(EVENT)
    h = _Handler()
    ev.add(h)
    _keep.append(h)
    tev = app.registerCustomEvent(TOOL_EVENT)
    th = _ToolHandler()
    tev.add(th)
    _keep.append(th)
    global _bridge
    _bridge = fusion_bridge.serve(_on_main_thread, INBOX)                       # the MCP server connects here (127.0.0.1 + token)
    threading.Thread(target=_poll, args=(app,), daemon=True).start()


def stop(context):
    _stop.set()
    if _bridge:
        _bridge.shutdown()
        (INBOX / fusion_bridge.FILE).unlink(missing_ok=True)
    adsk.core.Application.get().unregisterCustomEvent(EVENT)
    adsk.core.Application.get().unregisterCustomEvent(TOOL_EVENT)
