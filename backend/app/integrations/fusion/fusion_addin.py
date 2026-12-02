"""Fusion add-in: watches the inbox folder and runs every job that appears there (job.json without result.json), so the app can
send a part to Fusion without anyone opening a script. Install with backend/scripts/install_fusion_addin.py (it makes the TealCam
add-in folder: TealCam.py = this file, its manifest, and fusion_script.py), then in Fusion: Utilities > Add-Ins > TealCam > Run
(tick Run on Startup). Inbox: %USERPROFILE%/FusionInbox, or FUSION_INBOX.

fusion_planner.py (the machining plan) and fusion_script.py (building it in Fusion) are reloaded before every job: install newer ones
and the next job uses them, without restarting Fusion.
A job with a `cancel` file is never started (the app's Cancel button writes it)."""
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
import fusion_planner  # noqa: E402
import fusion_script  # noqa: E402

INBOX = Path(os.getenv("FUSION_INBOX") or Path.home() / "FusionInbox")
EVENT = "TealCamJob"
_stop = threading.Event()
_keep = []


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
    threading.Thread(target=_poll, args=(app,), daemon=True).start()


def stop(context):
    _stop.set()
    adsk.core.Application.get().unregisterCustomEvent(EVENT)
