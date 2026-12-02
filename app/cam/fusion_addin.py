"""Fusion add-in: watches the inbox folder and runs every job that appears there (job.json without result.json), so the app can
send a part to Fusion without anyone opening a script. Install: copy this file and fusion_script.py into one folder named
TealCam, add it in Scripts and Add-ins (+ Add-in) and tick Run on Startup. Inbox: %USERPROFILE%/FusionInbox, or FUSION_INBOX."""
import os
import threading
import traceback
from pathlib import Path

import adsk.core

import fusion_script

INBOX = Path(os.getenv("FUSION_INBOX") or Path.home() / "FusionInbox")
EVENT = "TealCamJob"
_stop = threading.Event()
_keep = []


class _Handler(adsk.core.CustomEventHandler):
    def notify(self, args):
        for d in sorted(INBOX.glob("*/job.json")):
            if (d.parent / "result.json").exists() or (d.parent / "running").exists():
                continue
            (d.parent / "running").write_text("1")
            try:
                fusion_script.run_job(str(d.parent), quiet=True)            # result.json is written even when steps fail
            except Exception:
                (d.parent / "result.json").write_text('{"fatal": %r}' % traceback.format_exc(limit=3))
            finally:
                (d.parent / "running").unlink(missing_ok=True)


def _poll(app):
    while not _stop.wait(3):                                                # fireCustomEvent is the thread-safe way into Fusion's UI thread
        if any(not (d.parent / "result.json").exists() and not (d.parent / "running").exists() for d in INBOX.glob("*/job.json")):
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
