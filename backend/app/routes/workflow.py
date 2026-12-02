"""A part's build job (the workflow): its status, live progress and pictures, dimensions, preview / mesh / downloads, and the
designer's decisions."""
from __future__ import annotations

from urllib.parse import parse_qs, urlparse

from app import server

from app.routes import get, post

ORIGIN = "Use this app's confirmation controls to continue the workflow"       # native actions must be explicit same-origin JSON requests


@get(r"/api/workflow/result/([0-9a-f]{12})")
def latest(req, rid):
    try:
        return req._json(200, server.WORKFLOW.latest(rid))
    except (ValueError, OSError) as ex:
        return req._json(409, {"error": str(ex)})


@get(r"/api/workflow/([0-9a-f]{12})/dimensions")
def dimensions(req, jid):                                                   # drawing vs model, per step, placed on the review mesh
    try:
        q = parse_qs(urlparse(req.path).query).get("accuracy", [""])[0]
        accuracy = float(q) if q else None
        if accuracy is not None and not 0.0005 <= accuracy <= 5:
            raise ValueError("accuracy must be between 0.0005 and 5 mm")
        return req._json(200, server.job_dimensions(jid, accuracy))
    except (ValueError, OSError, KeyError) as ex:
        return req._json(409, {"error": str(ex)})


@get(r"/api/workflow/([0-9a-f]{12})/(progress|live/([a-z0-9_]{1,40})\.png)")
def progress(req, jid, what, picture):                                      # a build's live progress and its pictures
    folder = server.WORKFLOW.folder(jid)
    if what == "progress":
        f = folder / "progress.json"
        from app.domain.assembly.jobs import read_json
        return req._json(200, read_json(f) if f.is_file() else {"steps": [], "log": [], "phase": "waiting"})
    f = folder / "drawing.png" if picture == "drawing" else folder / "live" / f"{picture}.png"
    return req._send(200, f.read_bytes(), "image/png") if f.is_file() else req._json(404, {"error": "no picture yet"})


@get(r"/api/workflow/([0-9a-f]{12})(?:/(preview|mesh|download/(SLDPRT|SLDASM|STEP|STL|BUNDLE)))?")
def job(req, jid, kind, fmt):
    try:
        if kind is None:
            return req._json(200, server.WORKFLOW.status(jid))
        artifact = server.WORKFLOW.artifact(jid, fmt or kind)
        if kind == "mesh":
            from app.domain.geometry.preview import read_stl
            import numpy as np
            mesh = read_stl(artifact)
            if len(mesh) > 250000 or not np.isfinite(mesh).all():
                raise ValueError("Mesh is too large or invalid for interactive review; use the saved preview and SolidWorks")
            return req._json(200, {"triangles": mesh.reshape(-1).round(5).tolist(), "unit": "mm"})
        return req._send(200, artifact.read_bytes(), "image/png" if kind == "preview" else "application/octet-stream")
    except (ValueError, OSError, KeyError) as ex:
        return req._json(409, {"error": str(ex)})


@post(r"/api/workflow/start", origin=ORIGIN)
def start(req, body, llm, rid):
    job = server.WORKFLOW.create(str(body.get("result_id", "")), str(body.get("attempt", "")))
    if body.get("build") is True:
        gaps = [str(g) for g in body.get("accepted_gaps") or [] if isinstance(g, str)]
        job = server.WORKFLOW.action(job["id"], job["revision"], "build", accepted_gaps=gaps)
    return req._json(200, job)


@post(r"/api/workflow/decision", origin=ORIGIN)
def decision(req, body, llm, rid):
    decision = {key: body[key] for key in ("review_hash", "compared_drawing", "checked_measurements", "message", "params", "accepted_gaps") if key in body}
    if body.get("action") == "correct" and body.get("use_selection") is True and str(decision.get("message", "")).strip():
        from app.integrations.solidworks.panel import read_selection, say_selection          # read NOW, as the designer presses Send (the panel's view may be old)
        picked = say_selection(read_selection())
        if picked:
            decision["message"] = f"{decision['message'].strip()}\n[Selected in SolidWorks, model coordinates: {picked}]"
    return req._json(200, server.WORKFLOW.action(str(body.get("job_id", "")), body.get("revision"), str(body.get("action", "")), **decision))
