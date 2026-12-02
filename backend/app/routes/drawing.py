"""Reading a drawing and reviewing it: uploads, results, the chat, review / plan / assess / clarify, pages, traces and run files."""
from __future__ import annotations

import hashlib
import json

from app.core import config
from app.domain.drawing.model import Resolutions
from app import server

from app.routes import get, post

BUSY = "A review or plan is running. Wait for it to finish."


@get(r"/api/config")
def settings(req):
    return req._json(200, {"providers": server.providers(), "default": config.WORKER_LLM_PROVIDER, "max_files": server.MAX_FILES,
                           "models": {"domo": config.DOMO_MODEL, "gemini": config.GEMINI_MODEL}})


@get(r"/api/system")
def system(req):
    """What the app is connected to: SolidWorks, the Fusion add-in, the model, and recent Fusion jobs (the System page)."""
    from app.integrations.fusion import export as fusion
    from app.services.parts import solidworks_status
    try:
        sw = solidworks_status()
    except Exception as ex:                                                   # not Windows / no SolidWorks: say so, never fail the page
        sw = {"ready": False, "detail": str(ex)[:200]}
    return req._json(200, {"solidworks": sw, "fusion": {**fusion.bridge_status(), "inbox": str(fusion.INBOX), "jobs": fusion.list_jobs()},
                           "model": {"providers": server.providers(), "default": config.WORKER_LLM_PROVIDER,
                                     "names": {"domo": config.DOMO_MODEL, "gemini": config.GEMINI_MODEL}}})


@get(r"/api/results")
def results(req):
    return req._json(200, {"results": server.recent_results()})


@get(r"/api/harness")
def harness(req):
    from app.agents.harness import capabilities
    return req._json(200, capabilities())


@get(r"/api/chat/([0-9a-f]{12})")
def chat(req, rid):
    try:
        return req._json(200, server.chat_history(rid))
    except (ValueError, OSError) as ex:
        return req._json(409, {"error": str(ex)})


@get(r"/api/page/(.*)")
def page(req, rest):
    sha = rest.rsplit("/", 1)[-1]
    data = server.default_cache().get_blob(sha) if server._HEX.match(sha) else None
    if data is None and server._HEX.fullmatch(sha):
        retained = server.EVIDENCE / "blobs" / sha
        if retained.is_file():
            candidate = retained.read_bytes()
            if hashlib.sha256(candidate).hexdigest() == sha:
                data = candidate
    return req._send(200, data, "image/png") if data else req._json(404, {"error": "no such page"})


@get(r"/api/result/(.*)")
def result(req, rest):
    rid = rest.rsplit("/", 1)[-1]
    f = server.RESULTS / f"{rid}.json"
    if not server._ID.fullmatch(rid) or not f.is_file():
        return req._json(404, {"error": "no such result"})
    try:
        return req._json(200, server.result_with_design(rid))
    except (ValueError, OSError, KeyError) as ex:
        return req._json(409, {"error": f"Saved evidence needs attention: {ex}"})


@get(r"/api/design/([0-9a-f]{12})(?:/([0-9a-f]{12}))?/list")
def design_list(req, rid, attempt):
    try:
        return req._json(200, server.downloadable_list(rid, attempt))
    except (ValueError, OSError) as ex:
        return req._json(409, {"error": str(ex)})


@get(r"/api/trace/(.*)")
def trace(req, rest):                                                       # the run's events (also for a run that failed)
    rid = rest.rsplit("/", 1)[-1]
    f = server.RUNS / rid / "trace.jsonl"
    if not (server._ID.match(rid) and f.is_file()):
        return req._json(404, {"error": "no trace for this run"})
    return req._json(200, [json.loads(line) for line in f.read_text(encoding="utf-8").splitlines() if line.strip()])


@get(r"/api/run/([0-9a-f]{12})/(file/([^/]+)|log)")
def run_file(req, rid, _, name):                                            # a file the model was shown / answered, or run.log
    f = server.RUNS / rid / ("run.log" if name is None else f"files/{name}")
    if name is not None and not server._FILE.match(name) or not f.is_file():
        return req._json(404, {"error": "no such file"})
    ctype = {"png": "image/png", "jpeg": "image/jpeg", "webp": "image/webp", "json": "text/plain; charset=utf-8",
             "pdf": "application/pdf"}.get(f.suffix.lstrip("."), "text/plain; charset=utf-8")
    return req._send(200, f.read_bytes(), ctype)


@post(r"/api/read")
def read(req, body, llm, rid):
    if body.get("stream") is True:
        return req._read_stream(rid, body, llm)
    return req._json(200, server.run(rid, body.get("files") or [], llm, bool(body.get("read")), workflow=body.get("workflow") is True,
                                     progressive=body.get("progressive") is True, strategy=body.get("strategy", "legacy")))


@post(r"/api/reread")
def reread(req, body, llm, rid):
    return req._json(200, server.reread_result(str(body.get("result_id", "")), rid, llm))


@post(r"/api/chat", origin="Send replies from this drawing workspace", lock="A review or plan is running. Wait for it to finish before replying.")
def chat_post(req, body, llm, rid):
    if body.get("mode") == "ask":
        return req._json(200, server.chat_question(str(body.get("result_id", "")), str(body.get("source_hash", "")), str(body.get("model_hash", "")),
                                                   body.get("text"), str(body.get("target", "note"))))
    if body.get("mode", "correct") != "correct":
        raise ValueError("Choose ask or correct chat mode")
    return req._json(200, server.chat_reply(str(body.get("result_id", "")), str(body.get("source_hash", "")), str(body.get("model_hash", "")),
                                            str(body.get("target", "note")), body.get("text"), measurement=body.get("measurement"), view=body.get("view")))


@post(r"/api/clarify", origin="Ask for suggestions from this drawing workspace", lock=BUSY)
def clarify(req, body, llm, rid):
    return req._json(200, server.clarify_suggestions(str(body.get("result_id", "")), llm))


@post(r"/api/assess", lock="A plan or assessment is already running. Wait for it to finish.")
def assess(req, body, llm, rid):
    return req._json(200, server.assess_result(str(body.get("result_id", "")), llm))


@post(r"/api/review", lock="A review is already being saved. Wait for it to finish.")
def review(req, body, llm, rid):
    reviewed = server.review_result(str(body.get("result_id", "")), str(body.get("source_hash", "")), Resolutions.model_validate(body.get("resolutions") or {}))
    server.start_lists_early(str(body.get("result_id", "")))                 # measurements approved: write the build lists now, not at the button
    return req._json(200, reviewed)


@post(r"/api/plan", lock="A plan is already running. Wait for it to finish.")
def plan(req, body, llm, rid):
    return req._json(200, server.plan_result(str(body.get("result_id", "")), str(body.get("source_hash", "")),
                                             Resolutions.model_validate(body.get("resolutions") or {}), llm))
