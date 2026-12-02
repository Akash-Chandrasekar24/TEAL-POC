"""Assembly drawings: a saved assembly attempt and its plan, reading / reviewing an assembly, and importing a component model."""
from __future__ import annotations

import base64

from app import server

from app.routes import get, post

BUSY = "A plan is already running. Wait for it to finish."


@get(r"/api/assembly/([0-9a-f]{12})/([0-9a-f]{12})(/plan)?")
def attempt(req, rid, attempt_id, plan):
    try:
        artifact = server.assembly_artifact(rid, attempt_id)
        return req._json(200, artifact["plan"] if plan else artifact)
    except (ValueError, OSError) as ex:
        return req._json(409, {"error": str(ex)})


@post(r"/api/assembly/model")
def model(req, body, llm, rid):
    return req._json(200, server.import_model(str(body.get("name", "")), base64.b64decode(body.get("data", ""), validate=True), server.MODELS))


@post(r"/api/assembly/read", lock=BUSY)
def read(req, body, llm, rid):
    return req._json(200, server.assembly_read_result(str(body.get("result_id", "")), llm))


@post(r"/api/assembly/review", lock=BUSY)
def review(req, body, llm, rid):
    return req._json(200, server.assembly_review_result(str(body.get("result_id", "")), str(body.get("attempt", "")), body.get("plan"),
                                                        body.get("review_notes")))
