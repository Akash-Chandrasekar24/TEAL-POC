"""The parts of a drawing: their overview, build lists, the AI resolving doubts, building everything, and assembling the parts."""
from __future__ import annotations

from app import server

from app.routes import get, post

BUSY = "A review or plan is running. Wait for it to finish."
FROM_WORKSPACE = "Start this from the drawing workspace"
BUILDS_FROM_WORKSPACE = "Start builds from this drawing workspace"
LISTS_FROM_WORKSPACE = "Create build lists from this drawing workspace"


@get(r"/api/parts/([0-9a-f]{12})")
def overview(req, rid):
    try:
        return req._json(200, server.parts_overview(rid))
    except (OSError, ValueError) as ex:
        return req._json(404, {"error": str(ex)})


@get(r"/api/pipeline/([0-9a-f]{12})")
def pipeline(req, rid):
    """The main agent's report: every part's stage from reading to G-code, and what it would step in on."""
    from app.agents import supervisor
    return req._json(200, {**supervisor.watch(rid), "stages": supervisor.STAGES, "people": sorted(supervisor.PEOPLE)})


def _ids(body):
    return str(body.get("result_id", "")), str(body.get("part_id", "")), (body.get("answers") if isinstance(body.get("answers"), list) else None)


@post(r"/api/parts/create", origin=LISTS_FROM_WORKSPACE, lock=BUSY)
def create(req, body, llm, rid):
    rid, pid, answers = _ids(body)
    return req._json(200, server.create_part_list(rid, pid, llm, answers=answers, work_it_out=body.get("work_it_out") is True))


@post(r"/api/parts/confirm", origin=LISTS_FROM_WORKSPACE, lock=BUSY)
def confirm(req, body, llm, rid):
    rid, pid, answers = _ids(body)
    return req._json(200, server.confirm_part_list(rid, pid, answers))


@post(r"/api/parts/upload", origin=LISTS_FROM_WORKSPACE, lock=BUSY)
def upload(req, body, llm, rid):
    rid, pid, _ = _ids(body)
    return req._json(200, server.upload_part_list(rid, pid, body.get("list")))


@post(r"/api/parts/answer", origin="Answer from the drawing workspace")
def answer(req, body, llm, rid):
    """The designer's answers to one part's doubts (the SolidWorks page): its build list is rewritten with them; nothing is built here."""
    return req._json(200, server.answer_part_doubts(str(body.get("result_id", "")), str(body.get("part_id", "")), body.get("answers"), llm))


@post(r"/api/parts/ai-resolve", origin=FROM_WORKSPACE)
def ai_resolve(req, body, llm, rid):
    ids = body.get("part_ids") if isinstance(body.get("part_ids"), list) else []
    return req._json(200, server.resolve_with_ai(str(body.get("result_id", "")), [str(i) for i in ids], llm))


@post(r"/api/parts/build-in-solidworks", origin=BUILDS_FROM_WORKSPACE)
def build_in_solidworks(req, body, llm, rid):
    return req._json(200, server.build_in_solidworks(str(body.get("result_id", "")), llm, again=body.get("again") is True))


@post(r"/api/parts/build-all", origin=BUILDS_FROM_WORKSPACE)
def build_all(req, body, llm, rid):
    return req._json(200, server.start_batch(str(body.get("result_id", "")), llm))


@post(r"/api/parts/approve-all", origin=BUILDS_FROM_WORKSPACE)
def approve_all(req, body, llm, rid):
    accepted = body.get("accepted_gaps") if isinstance(body.get("accepted_gaps"), dict) else {}
    return req._json(200, server.approve_batch(str(body.get("result_id", "")), str(body.get("batch_id", "")), accepted))


@post(r"/api/parts/assemble", origin=FROM_WORKSPACE, lock="A plan is already running. Wait for it to finish.")
def assemble(req, body, llm, rid):
    return req._json(200, server.assemble_parts(str(body.get("result_id", "")), llm))


@post(r"/api/parts/assemble-approve", origin=FROM_WORKSPACE)
def assemble_approve(req, body, llm, rid):
    return req._json(200, server.approve_assembly(str(body.get("result_id", "")), str(body.get("attempt", ""))))
