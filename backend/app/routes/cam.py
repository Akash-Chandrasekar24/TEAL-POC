"""Machining: programs, the library, downloads, the Fusion job, and the Machining panel's actions."""
from __future__ import annotations

from app import server

from app.routes import get, post


def _cam(fn):
    """A GET under /api/cam/: the query as a dict, its program version (or None), and a refused request as 409."""
    def run(req):
        q = req.query
        try:
            return fn(req, q, int(q["version"]) if q.get("version", "").isdigit() else None)
        except ValueError as ex:
            return req._json(409, {"error": str(ex)})
    return run


@get(r"/api/cam/library")
@_cam
def library(req, q, ver):
    from app.db import cam as cam_db
    return req._json(200, {"machines": cam_db.machines(), "materials": cam_db.materials(), "tools": cam_db.tools()})


@get(r"/api/cam/job")
@_cam
def job(req, q, ver):
    from app.agents import cam as cam_agents
    return req._json(200, cam_agents.status(q.get("id", "")))


@get(r"/api/cam/program")
@_cam
def program(req, q, ver):
    from app.domain.cam import service as cam
    return req._json(200, cam.open_program(q.get("result_id", ""), q.get("part_id", ""), ver))


@get(r"/api/cam/fusion")
@_cam
def fusion_job(req, q, ver):                                                # the Fusion CAM job: job.json + script (+ the part's STEP)
    if not ver:
        return req._json(404, {"error": "not found"})
    from app.db import cam as cam_db
    from app.integrations.fusion import export as cam_fusion
    prog = cam_db.program(q.get("result_id", ""), q.get("part_id", ""), ver)
    if not prog:
        raise ValueError("No such program version")
    step, meta = server._step_and_meta(prog["job_id"])                       # no STEP yet: the zip says where to put it
    name, data = cam_fusion.package(prog, step, meta)
    return req._send(200, data, "application/zip", {"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


@get(r"/api/cam/programs")
@_cam
def programs(req, q, ver):
    """Every program's newest version, with the drawing it belongs to (the Programs page)."""
    from app.db import cam as cam_db
    names = {r["id"]: r["name"] for r in server.recent_results(500)}
    rows = [{**p, "drawing": names.get(p["result_id"], p["result_id"])} for p in cam_db.latest_programs()]
    return req._json(200, {"programs": rows})


@get(r"/api/cam/fusion_status")
@_cam
def fusion_status(req, q, ver):
    from app.integrations.fusion import export as cam_fusion
    return req._json(200, cam_fusion.status(q.get("name", "")))


@get(r"/api/cam/download")
@_cam
def download(req, q, ver):
    if not ver:
        return req._json(404, {"error": "not found"})
    from app.domain.cam import service as cam
    name, data = cam.download(q.get("result_id", ""), q.get("part_id", ""), ver)
    return req._send(200, data, "text/plain; charset=utf-8", {"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


@post(r"/api/cam", origin="Use the Machining panel of this app")
def action(req, body, llm, rid):                                            # the person's actions (generate, edit, approve, machines)
    return req._json(200, server.cam_action(body, llm))
