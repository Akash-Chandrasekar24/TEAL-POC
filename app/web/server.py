r"""Local drawing workspace: extraction -> human review -> native build -> comparison -> confirmed export.

  .venv\Scripts\python -m app.web.server            then open http://127.0.0.1:8765

Standard library only, bound to 127.0.0.1 (this machine). The browser sends the files as base64 JSON, so no form parsing is needed.
Page pictures are served from the blob store; every result is saved in storage\web\<id>.json and reopens at http://127.0.0.1:8765/#<id>.
Model calls go through the cache: reading the same files again costs nothing.
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import json
import math
import os
import re
from urllib.parse import parse_qs, urlparse
import threading
from datetime import datetime, timezone
import time
import uuid
from functools import lru_cache
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from app import config, trace
from app.parallel import ordered_map
from app.cache import default_cache
from app.ingest import load_pages
from app.perception.segment import SEGMENT_V, segment_page
from app.drawing.model import DrawingModel, Resolutions, reconcile
from app.drawing.confidence import review_index,rubric_spec
from app.agent.orchestrator import Orchestrator
from app.agent.workers import ExtractionAgent, SolidWorksAgent
from app.menu import parse_reply
from app.runner import validate_list
from app.llm.base import LLMError
from app.assembly.assets import import_model
from app.assembly.jobs import read_json, write_json
from app.assembly.model import AssemblyPlan, digest, validate_plan
from app.drawing.readiness import readiness, source_quality
from .workflow import Workflow

HERE = Path(__file__).parent
RESULTS = config.PROJECT_ROOT / "storage" / "web"
UPLOADS = config.PROJECT_ROOT / "storage" / "uploads"
RUNS = config.PROJECT_ROOT / "storage" / "runs"                   # the trace of every run (app.trace)
PLANS = config.PROJECT_ROOT / "storage" / "plans"
ASSEMBLIES = config.PROJECT_ROOT / "storage/assembly/drafts"
MODELS = config.PROJECT_ROOT / "storage/assembly/models"
READINESS = config.PROJECT_ROOT / "storage/readiness"
CHATS = config.PROJECT_ROOT / "storage/chat"
ENRICHMENTS = config.PROJECT_ROOT / "storage/extraction"
EVIDENCE = config.PROJECT_ROOT / "storage/evidence"
_ENRICH_BOOT = uuid.uuid4().hex
_ENRICH_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="drawing-extraction")
_PLAN_LOCK = threading.Lock()  # one local planning request at a time; SolidWorks is never started here
_FILE = re.compile(r"^[0-9]{3}_[A-Za-z0-9._-]+$")
MAX_BODY = 60 * 1024 * 1024                    # 6 drawing files of a few MB each, base64-encoded
MAX_FILES = 6
_SAFE = re.compile(r"[^A-Za-z0-9._-]+")
_HEX = re.compile(r"^[0-9a-f]{64}$")
_ID = re.compile(r"^[0-9a-f]{12}$")


class _Counting:
    """Passes model calls through and adds up their tokens (a cache hit adds none)."""

    def __init__(self, inner):
        self.inner, self.model = inner, inner.model
        self.provider = getattr(inner, "provider", None)
        self.cache_settings = getattr(inner, "cache_settings", {})
        self.prompt = self.output = self.cached = 0
        self.calls = 0
        self._lock = threading.Lock()

    def generate_json(self, system, parts):
        with self._lock:
            self.calls += 1
        resp = self.inner.generate_json(system, parts)
        with self._lock:
            self.prompt += resp.usage.get("prompt_tokens", 0)
            self.output += resp.usage.get("output_tokens", 0)
            self.cached += bool(resp.usage.get("cached"))
        return resp

    def discard(self, system, parts):
        getattr(self.inner, "discard", lambda *a: None)(system, parts)


def providers() -> dict:
    return {"domo": bool(config.DOMO_INSTANCE and config.domo_token()), "gemini": bool(__import__("os").getenv("GEMINI_API_KEY", "").strip())}


def run(rid: str, files: list[dict], llm_name: str | None, read: bool, *, workflow: bool = False, progressive: bool = False, on_progress=None, strategy="legacy") -> dict:
    """Save the uploads, make pages, find the view boxes, and (read=True) read them with the model. -> the result shown on the page.
    Everything is traced to storage/runs/<rid>/ (also when it fails: the log says where and why)."""
    if not files or len(files) > MAX_FILES:
        raise ValueError(f"send 1 to {MAX_FILES} files")
    if strategy not in {"legacy", "r1", "r2"} or (strategy != "legacy" and not read):
        raise ValueError("Choose legacy, r1 or r2 extraction with model reading enabled")
    if read:
        llm_name = llm_name or config.WORKER_LLM_PROVIDER
    with trace.run(rid, RUNS / rid, save_files=config.TRACE_FILES, files=[str(f.get("name")) for f in files], llm=llm_name, read=read) as tr:
        folder = UPLOADS / rid
        folder.mkdir(parents=True, exist_ok=True)
        paths = []
        for i, f in enumerate(files, 1):
            name = _SAFE.sub("_", Path(str(f.get("name") or f"file{i}")).name)[:80] or f"file{i}"
            path = folder / f"{i}_{name}"
            try:
                path.write_bytes(base64.b64decode(f.get("data") or "", validate=True))
            except ValueError:
                raise ValueError(f"{name}: the upload is not valid base64") from None
            paths.append(path)
        started = time.monotonic()
        cache = default_cache()
        pages = load_pages(paths, cache=cache, tenant=config.TENANT)            # PDF pages at 300 DPI; pictures as they are
        from .pins import file_shas, pinned_for
        pinned = pinned_for(file_shas(paths)) if read else None
        if pinned:                                                              # a verified drawing: its finished result opens at once
            tr.event("run", "pinned result", result_id=pinned)
            result = result_with_design(pinned)
            if on_progress:
                on_progress({"event": "started", "id": pinned, "total": len(result["pages"])})
                for page in result["pages"]:
                    on_progress({"event": "page", "id": pinned, "page": page, "total": len(result["pages"])})
            return {**result, "pinned": True}
        if on_progress:
            on_progress({"event":"started", "id":rid, "total":len(pages)})
        llm = None
        supervisor = None
        if read:
            from app.llm import make_client
            llm = _Counting(make_client(llm_name, reasoning_effort=config.EXTRACTION_REASONING_EFFORT))
            supervisor = Orchestrator(extraction=ExtractionAgent(llm))
            tr.event("run", "model", provider=llm_name, model=llm.model, cache=config.LLM_CACHE)
        def read_one(page):
            cache.put_blob(page.png)                                              # served by /api/page/<sha>
            agent_views = read and (workflow or strategy != "legacy")
            boxes = [] if agent_views else [b.box for b in segment_page(page.png, page.sha, cache=cache, tenant=config.TENANT) if b.kind == "view"]
            item = {"no": page.no, "source": Path(page.source).name.split("_", 1)[-1], "source_page": page.source_page,
                    "width": page.width, "height": page.height, "sha": page.sha, "boxes": boxes, "read": None}
            if llm is not None:
                if strategy != "legacy":
                    from app.perception.ocr import read_ocr
                    item["read"] = asdict(supervisor.read_hybrid(page.no, page.png, read_ocr(page.png), strategy))
                else:
                    item["read"] = asdict(supervisor.read_page(page.no, page.png, None if agent_views else boxes))
                if agent_views or strategy != "legacy":
                    item["boxes"] = [view["box"] for view in item["read"]["views"]]
                    item["region_source"] = "agent"
            tr.event("run", "page ready", page=page.no, pages=len(pages))
            if on_progress:
                on_progress({"event":"page", "id":rid, "page":item, "total":len(pages)})
            return item
        out_pages = ordered_map(read_one, pages, workers=config.PAGE_WORKERS)
        result = {"id": rid, "llm": llm_name if read else None, "seconds": round(time.monotonic() - started, 1), "pages": out_pages,
                  "segmentation_version": SEGMENT_V,
                  "calls": sum((p["read"] or {}).get("calls", 0) for p in out_pages),
                  "tokens": {"prompt": llm.prompt, "output": llm.output, "cached_calls": llm.cached} if llm else None}
        result["source_quality"] = [{"page": p.no, **source_quality(p.png)} for p in pages]
        seen_pages = {}
        result["duplicate_pages"] = []
        for p in pages:
            if p.sha in seen_pages:
                result["duplicate_pages"].append({"page": p.no, "same_as": seen_pages[p.sha]})
            seen_pages.setdefault(p.sha, p.no)
        if read:
            result["measurement_review_policy"]="agent-confidence-v1"
            result["confidence_policy"]=rubric_spec()
            result["drawing_model"] = reconcile(result).model_dump()
            result["measurement_review"]=review_index(result,DrawingModel.model_validate(result["drawing_model"]))
            result["review_hash"] = DrawingModel.model_validate(result["drawing_model"]).digest()
            if strategy != "legacy":
                result["extraction_strategy"] = strategy
                result["extracted_features"] = [p["read"]["evidence"]["features"] for p in out_pages]
                result["extraction_status"] = "needs_attention" if any(p["read"]["issues"] for p in out_pages) else "complete"
                result["evidence_review"] = "pending"
                result["calls"] = llm.calls
            if workflow and not progressive and strategy == "legacy":
                # Feature observations belong to extraction and are shown before
                # the CAD worker gets the reviewed evidence.
                try:
                    pictures = {p.no: p.png for p in pages}
                    observed = supervisor.interpret(DrawingModel.model_validate(result["drawing_model"]), pictures)
                    result["extracted_features"] = [item.model_dump() for item in observed]
                except (LLMError, ValueError) as ex:
                    result["feature_extraction_error"] = str(ex)[:500]
                result["calls"] = llm.calls
                result["tokens"] = {"prompt": llm.prompt, "output": llm.output, "cached_calls": llm.cached}
                result["seconds"] = round(time.monotonic() - started, 1)
            result["harness"] = supervisor.harness.snapshot()
        tr.event("run", "summary", pages=len(out_pages), view_boxes=sum(len(p["boxes"]) for p in out_pages), calls=result["calls"],
                 tokens=result["tokens"], dims=sum(len(p["read"]["dims"]) for p in out_pages if p["read"]))
        RESULTS.mkdir(parents=True, exist_ok=True)
        (RESULTS / f"{rid}.json").write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        if strategy != "legacy":
            from app.perception.evidence import EvidenceStore
            import io
            from PIL import Image
            images = {}
            for page, item in zip(pages, out_pages):
                images[f"page{page.no}"] = page.png
                with Image.open(io.BytesIO(page.png)) as image:
                    for view in item["read"]["views"]:
                        buffer = io.BytesIO()
                        image.crop(view["box"]).save(buffer, "PNG")
                        images[f"P{page.no}.v{view['no']}"] = buffer.getvalue()
            binding = EvidenceStore(EVIDENCE).publish(result,
                {"pages":[p["read"]["evidence"] for p in out_pages],"human_review":"pending","cad_ready":False}, images)
            # Binding is response-only. The immutable original result remains unchanged.
            return {**result, "evidence_binding":binding, "full_extraction_seconds":round(time.monotonic()-started,3)}
        if workflow and read and progressive:
            pending = {"source_hash": digest(result), "boot": _ENRICH_BOOT, "extraction_status": "processing"}
            write_json(ENRICHMENTS / f"{rid}.json", pending)
            _ENRICH_POOL.submit(_enrich_result, rid, llm_name, pending)
            return {**result, "extraction_status": "processing"}
        if workflow and read and any((p.get("read") or {}).get("title_block", {}).get("document_kind") in {"assembly", "detail_sheet", "mixed"} for p in out_pages):
            try:
                result = {**result, "assembly": assembly_read_result(rid, llm_name, client=llm)}
            except (LLMError, ValueError) as ex:
                result = {**result, "assembly_extraction_error": str(ex)[:500]}
    return result


def _enrich_result(rid, provider, pending):
    """Complete feature/BOM observations without modifying immutable source or human reviews."""
    started = time.monotonic()
    report = dict(pending)
    try:
        source = assembly_source(rid)
        from app.llm import make_client
        worker = Orchestrator(extraction=ExtractionAgent(make_client(provider, reasoning_effort=config.EXTRACTION_REASONING_EFFORT)))
        pictures = {p["no"]: default_cache().get_blob(p["sha"]) for p in source["pages"]}
        if any(value is None for value in pictures.values()):
            raise ValueError("The original drawing image is unavailable")
        attempt = uuid.uuid4().hex[:12]
        report["extraction_run_id"] = attempt
        with trace.run(attempt, RUNS / attempt, result_id=rid, task="feature_extraction"):
            report["extracted_features"] = [p.model_dump() for p in worker.interpret(reconcile(source), pictures)]
            if any((p.get("read") or {}).get("title_block", {}).get("document_kind") in {"assembly", "detail_sheet", "mixed"} for p in source["pages"]):
                assembly_read_result(rid, provider)
        report["extraction_status"] = "complete"
    except Exception as ex:
        report["extraction_status"] = "needs_attention"
        report["feature_extraction_error"] = f"{type(ex).__name__}: {str(ex)[:400]}"
    finally:
        report["extraction_seconds"] = round(time.monotonic() - started, 1)
        write_json(ENRICHMENTS / f"{rid}.json", report)


def recent_results(limit: int = 40) -> list[dict]:
    """Saved drawing results, newest first: what the 'Recent drawings' panel lists."""
    out = []
    for path in sorted(RESULTS.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not _ID.fullmatch(str(data.get("id", ""))):
            continue
        pages = data.get("pages") or []
        sources = sorted({str(p.get("source", "")) for p in pages if p.get("source")})      # already the uploaded file name
        out.append({"id": data["id"], "name": ", ".join(sources) or data["id"], "pages": len(pages),
                    "readings": sum(len((p.get("read") or {}).get("dims", [])) for p in pages),
                    "saved": path.stat().st_mtime, "status": data.get("extraction_status") or "read"})
    return out


def result_with_design(rid: str) -> dict:
    if not _ID.fullmatch(rid):
        raise ValueError("invalid drawing result id")
    result = json.loads((RESULTS / f"{rid}.json").read_text(encoding="utf-8"))
    original_hash = digest(result)
    if result.get("extraction_strategy") in {"r1", "r2"}:
        from app.perception.evidence import EvidenceStore, digest as evidence_digest
        store = EvidenceStore(EVIDENCE)
        evidence = store.load(result)
        result["evidence_binding"] = {"revision":evidence["revision"],"sha256":evidence_digest(evidence),
                                      "source_result_hash":evidence["source_result_hash"]}
    result["drawing_model"] = reconcile(result).model_dump()
    latest = PLANS / rid / "latest.json"
    if latest.is_file():
        artifact = json.loads(latest.read_text(encoding="utf-8"))
        if artifact["model"]["source_hash"] == result["drawing_model"]["source_hash"]:
            if artifact.get("plan", {}).get("status") == "needs_review" and not artifact["plan"].get("draft"):
                # a saved REVIEW (no plan, nothing approved or built): recount its open questions with the current rules.
                # Planned artifacts stay pinned: the build step checks their model hash.
                fresh = reconcile(result, Resolutions.model_validate(artifact["model"]["resolutions"]))
                artifact = {**artifact, "model": fresh.model_dump(), "review_hash": fresh.digest(),
                            "plan": {**artifact["plan"], "questions": fresh.issues}}
            result["design"] = artifact
            result["drawing_model"] = artifact["model"]
    scope = READINESS / rid / "latest.json"
    if scope.is_file():
        assessment = json.loads(scope.read_text(encoding="utf-8"))
        if assessment["source_hash"] == digest({"pages": result["pages"]}):
            result["readiness"] = assessment
    assembly_latest = ASSEMBLIES / rid / "latest.json"
    if assembly_latest.is_file():
        saved = json.loads(assembly_latest.read_text(encoding="utf-8"))
        result["assembly"] = assembly_artifact(rid, saved["id"])
    result["review_hash"] = DrawingModel.model_validate(result["drawing_model"]).digest()
    result["measurement_review"]=review_index(result,DrawingModel.model_validate(result["drawing_model"]))
    result["confidence_policy"]=rubric_spec()
    extra = ENRICHMENTS / f"{rid}.json"
    if extra.is_file():
        observed = json.loads(extra.read_text(encoding="utf-8"))
        if observed.get("source_hash") == original_hash:
            if observed.get("extraction_status") == "processing" and observed.get("boot") != _ENRICH_BOOT:
                observed.update(extraction_status="needs_attention", feature_extraction_error="Feature extraction was interrupted. Re-extract the drawing to continue.")
            for key in ("extracted_features", "feature_extraction_error", "extraction_status", "extraction_seconds", "extraction_run_id"):
                if key in observed:
                    result[key] = observed[key]
    return result


def reread_result(rid, new_id, llm_name=None):
    source = assembly_source(rid)
    originals = UPLOADS / rid
    files = []
    if originals.is_dir():
        files = [{"name": path.name.split("_", 1)[-1], "data": base64.b64encode(path.read_bytes()).decode("ascii")}
                 for path in sorted(originals.iterdir()) if path.is_file()]
    if not files:
        for page in source["pages"]:
            data = default_cache().get_blob(page["sha"])
            if data is None:
                raise ValueError("The saved source image is unavailable. Upload the original drawing again.")
            files.append({"name": f"page_{page['no']}.png", "data": base64.b64encode(data).decode("ascii")})
    return run(new_id, files, llm_name or source.get("llm"), True, workflow=True, progressive=True)


def review_result(rid, source_hash, resolutions):
    source = assembly_source(rid)
    model = reconcile(source, resolutions)
    if model.source_hash != source_hash:
        raise ValueError("The source reading changed. Reopen it before saving corrections.")
    attempt = uuid.uuid4().hex[:12]
    artifact = {"id": attempt, "result_id": rid, "llm": source.get("llm"), "model": model.model_dump(), "review_hash": model.digest(), "measurement_review":review_index(source,model), "seconds": 0,
                "plan": {"status": "needs_review", "questions": model.issues, "draft": None, "provenance": {}, "calls": 0, "approved": False}}
    write_json(PLANS / rid / f"{attempt}.json", artifact)
    write_json(PLANS / rid / "latest.json", artifact)
    return artifact


def chat_history(rid):
    source_hash = reconcile(assembly_source(rid)).source_hash
    path = CHATS / rid / "messages.json"
    history = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []
    return [entry for entry in history if entry.get("source_hash") == source_hash]


def chat_reply(rid, source_hash, model_hash, target, text, *, measurement=None, view=None):
    """Apply explicit chat replies to the existing review layer, never to CAD.

    This acknowledges a saved human correction; planning and native approval
    remain separate actions. No conversational model invents numeric values.
    """
    if not isinstance(text, str) or not text.strip() or len(text) > 4000:
        raise ValueError("Enter a reply of up to 4000 characters")
    result = result_with_design(rid)
    model = DrawingModel.model_validate(result["drawing_model"])
    if model.source_hash != source_hash or model.digest() != model_hash:
        raise ValueError("The drawing review changed. Refresh it before sending this reply.")
    resolutions = model.resolutions.model_dump()
    text = text.strip()
    if target == "note":
        note = "\n".join(value for value in (resolutions["note"], text) if value)
        if len(note) > 4000:
            raise ValueError("The combined clarification is too long. Edit the drawing clarification in the review.")
        resolutions["note"] = note
        answer = "Your clarification is saved for the next planning step. Continue from the measurement review when you are ready."
    elif target in {d.id for d in model.dimensions}:
        resolutions["dimensions"] = [d for d in resolutions["dimensions"] if d["id"] != target]
        resolutions["dimensions"].append({"id": target, "confirmed": True, "text": text})
        answer = f"Saved {target} as {text}. Check the updated reading in the workspace, then continue the review."
    else:
        questions = {f"P{p['no']}.u{i}": question for p in result["pages"] for i, question in enumerate((p.get("read") or {}).get("issues", []), 1)}
        if target not in questions:
            raise ValueError("Choose a current measurement or drawing question to reply to")
        existing = next((c for c in resolutions["clarifications"] if c["id"] == target), None)
        clarification = existing.copy() if existing else {"id": target, "text": None, "views": []}
        clarification["answer"] = text
        if measurement is not None:
            if not isinstance(measurement, str) or not measurement.strip():
                raise ValueError("Enter the corrected printed measurement")
            clarification.update(text=measurement.strip(), views=[view] if view else [])
        resolutions["clarifications"] = [c for c in resolutions["clarifications"] if c["id"] != target] + [clarification]
        answer = f"Saved your source clarification for {target}. Continue from the measurement review; any remaining questions will stay visible."
    corrected = Resolutions.model_validate(resolutions)
    candidate = reconcile(assembly_source(rid), corrected)
    if target in {d.id for d in model.dimensions}:
        # An arbitrary sentence must not become a confirmed numeric measurement.
        next(d for d in candidate.dimensions if d.id == target).nominal()
    history = chat_history(rid)
    artifact = review_result(rid, source_hash, corrected)
    entry = {"id": uuid.uuid4().hex[:12], "source_hash": source_hash, "target": target, "review_id": artifact["id"],
             "reply": text, "measurement": measurement, "view": view, "acknowledgement": answer}
    history.append(entry)
    write_json(CHATS / rid / "messages.json", history)
    return {"entry": entry, "history": history, "review": artifact, "review_hash": candidate.digest()}


def chat_question(rid,source_hash,model_hash,text,target="note"):
    from app.drawing.conversation import answer_question
    result=result_with_design(rid)
    model=DrawingModel.model_validate(result["drawing_model"])
    if model.source_hash!=source_hash or model.digest()!=model_hash:
        raise ValueError("The drawing review changed. Refresh it before asking this question.")
    response=answer_question(result,model,text,target)
    history=chat_history(rid)
    entry={"id":uuid.uuid4().hex[:12],"kind":"question","source_hash":source_hash,"model_hash":model_hash,
           "target":target,"reply":text.strip(),"acknowledgement":response["answer"],
           "citations":response["citations"],"scope":response["scope"]}
    history.append(entry)
    write_json(CHATS/rid/"messages.json",history)
    return {"entry":entry,"history":history,"review_hash":model.digest()}


def clarify_suggestions(rid: str, llm_name=None, client=None) -> dict:
    """AI-drafted answers to the open clarification questions. Proposals only: nothing is saved until the reviewer accepts each one."""
    from app.drawing.clarify import open_questions
    from app.llm import make_client
    result = result_with_design(rid)
    model = DrawingModel.model_validate(result["drawing_model"])
    questions = open_questions(result, model)
    if not questions:
        return {"id": None, "result_id": rid, "source_hash": model.source_hash, "model_hash": model.digest(), "suggestions": [], "calls": 0}
    attempt = uuid.uuid4().hex[:12]
    with trace.run(attempt, RUNS / attempt, save_files=config.TRACE_FILES, workflow="clarification_suggestions", drawing_result=rid):
        supervisor = Orchestrator(extraction=ExtractionAgent(client if client is not None else make_client(llm_name or result.get("llm") or config.WORKER_LLM_PROVIDER,
                                                                                                          reasoning_effort=config.EXTRACTION_REASONING_EFFORT)))
        out, calls = [], 0
        try:
            for page in model.pages:
                mine = [q for q in questions if q["page"] == page.no]
                if not mine:
                    continue
                png = default_cache().get_blob(next(p["sha"] for p in result["pages"] if p["no"] == page.no))
                if png is None:
                    raise ValueError(f"Page {page.no}: original page is unavailable")
                found = supervisor.suggest_clarifications(page.no, png, mine, [v.model_dump() for v in page.views],
                                                          [d.effective_text for d in model.dimensions if d.page == page.no])
                out.extend({**s, "page": page.no} for s in found)
                calls += 1
        except LLMError as ex:
            ex.run_id = attempt
            raise
    return {"id": attempt, "result_id": rid, "source_hash": model.source_hash, "model_hash": model.digest(), "suggestions": out, "calls": calls,
            "note": "Proposals only. Nothing is saved until you accept each one."}


def assess_result(rid: str, llm_name=None, client=None) -> dict:
    from app.llm import make_client
    source = assembly_source(rid)
    attempt = uuid.uuid4().hex[:12]
    with trace.run(attempt, RUNS / attempt, save_files=config.TRACE_FILES, workflow="reconstruction_readiness", drawing_result=rid):
        supervisor = Orchestrator(extraction=ExtractionAgent(client if client is not None else make_client(llm_name or source.get("llm") or config.WORKER_LLM_PROVIDER, reasoning_effort=config.EXTRACTION_REASONING_EFFORT)))
        assessments, qualities = [], []
        try:
            for page in source["pages"]:
                png = default_cache().get_blob(page["sha"])
                if png is None:
                    raise ValueError(f"Page {page['no']}: original page is unavailable")
                qualities.append(source_quality(png))
                assessments.append(supervisor.assess_page(png))
        except LLMError as ex:
            ex.run_id = attempt
            raise
        artifact = {"id": attempt, "result_id": rid, "source_hash": digest({"pages": source["pages"]}),
                    "assessments": [a.model_dump() for a in assessments], "report": readiness(assessments, qualities),
                    "harness": supervisor.harness.snapshot()}
        write_json(READINESS / rid / f"{attempt}.json", artifact)
        write_json(READINESS / rid / "latest.json", artifact)
        return artifact


def plan_result(rid: str, source_hash: str, resolutions: Resolutions, llm_name: str | None = None, client=None) -> dict:
    """Plan a saved read; only corrections are accepted from the browser, never CAD params.

    Immutable attempts retain evidence and proposed geometry. latest.json is an
    atomic pointer snapshot. A source hash prevents applying reviews to changed
    drawings. Creating a plan never starts a job or bypasses its approval pause.
    """
    if not _ID.fullmatch(rid):
        raise ValueError("invalid drawing result id")
    result = json.loads((RESULTS / f"{rid}.json").read_text(encoding="utf-8"))
    if result.get("extraction_strategy") in {"r1", "r2"}:
        from app.perception.evidence import EvidenceStore
        EvidenceStore(EVIDENCE).load(result)
        raise ValueError("R1/R2 are extraction evaluation modes. Their evidence is pending engineering acceptance; CAD execution remains available through the existing reviewed extraction workflow.")
    model = reconcile(result, resolutions)
    if any((p.get("read") or {}).get("title_block", {}).get("document_kind") in {"assembly", "detail_sheet", "mixed"} for p in result["pages"]):
        raise ValueError("The source reader identified multiple components. Use separate component plans and the assembly workflow before creating a native 2D sheet.")
    if model.source_hash != source_hash:
        raise ValueError("The source reading changed. Reopen the result and review it again.")
    scope_path = READINESS / rid / "latest.json"
    if scope_path.is_file():
        scope = json.loads(scope_path.read_text(encoding="utf-8"))
        if scope["source_hash"] != digest({"pages": result["pages"]}):
            raise ValueError("The reconstruction assessment is stale; reassess the source")
        if any(a["document_kind"] in {"assembly", "detail_sheet", "mixed"} for a in scope["assessments"]):
            raise ValueError("This source contains an assembly or multiple detail parts. Use reviewed component plans/models and the assembly workflow; the single-part compiler cannot reconstruct the whole sheet.")
    attempt = uuid.uuid4().hex[:12]
    started = time.monotonic()
    with trace.run(attempt, RUNS / attempt, save_files=config.TRACE_FILES, drawing_result=rid, workflow="planning") as tr:
        llm = execution_llm = None
        supervisor = None
        pictures = {}
        try:
            if not model.issues:
                from app.llm import make_client
                provider = llm_name or result.get("llm") or config.WORKER_LLM_PROVIDER
                llm = _Counting(client if client is not None else make_client(provider, reasoning_effort=config.EXTRACTION_REASONING_EFFORT))
                # Injection retains the old single scripted client for callers/tests.
                # Production workers have independent clients using the same provider.
                execution_llm = llm if client is not None else _Counting(make_client(provider, reasoning_effort=config.CAD_REASONING_EFFORT))
                cache = default_cache()
                for page in model.pages:
                    picture = cache.get_blob(page.sha)
                    if picture is not None:
                        pictures[page.no] = picture
            supervisor = Orchestrator(ExtractionAgent(llm), SolidWorksAgent(execution_llm))
            report = supervisor.plan(model, pictures)
        except LLMError as ex:
            ex.run_id = attempt
            raise
        except ValueError as ex:
            # Malformed or ungrounded proposals are review failures, never lists.
            tr.warn("plan", "proposal refused", reason=str(ex))
            report = {"version": "1", "model_hash": model.digest(), "status": "needs_information",
                      "questions": [f"The proposed plan was refused: {ex}"], "draft": None, "approved": False,
                      "provenance": {}}
        counters = [] if llm is None else [llm] if execution_llm is llm else [llm, execution_llm]
        report["calls"] = sum(c.calls for c in counters)
        artifact = {"id": attempt, "result_id": rid, "llm": llm_name or result.get("llm") or config.WORKER_LLM_PROVIDER,
                    "model": model.model_dump(), "review_hash": model.digest(), "measurement_review":review_index(result,model), "plan": report,
                    "seconds": round(time.monotonic() - started, 1),
                    "tokens": {"prompt": sum(c.prompt for c in counters), "output": sum(c.output for c in counters),
                               "cached_calls": sum(c.cached for c in counters)} if counters else None}
        artifact["harness"] = supervisor.harness.snapshot() if supervisor is not None else None
        folder = PLANS / rid
        folder.mkdir(parents=True, exist_ok=True)
        encoded = json.dumps(artifact, indent=2, ensure_ascii=False)
        (folder / f"{attempt}.json").write_text(encoded, encoding="utf-8")
        temporary = folder / f"{attempt}.tmp"
        temporary.write_text(encoded, encoding="utf-8")
        os.replace(temporary, folder / "latest.json")
        tr.event("plan", "saved", result_id=rid, status=report["status"], calls=report["calls"])
    return artifact


def downloadable_list(rid: str, attempt: str | None = None) -> dict:
    result = result_with_design(rid)
    artifact = result.get("design")
    if attempt is not None:
        if not _ID.fullmatch(attempt):
            raise ValueError("invalid planning attempt id")
        artifact = json.loads((PLANS / rid / f"{attempt}.json").read_text(encoding="utf-8"))
        if artifact["result_id"] != rid:
            raise ValueError("planning attempt belongs to another drawing")
    if not artifact or artifact["plan"]["status"] != "ready_for_approval":
        raise ValueError("Resolve the drawing questions before downloading a build list")
    model = reconcile(result, Resolutions.model_validate(artifact["model"]["resolutions"]))
    if model.source_hash != artifact["model"]["source_hash"] or model.digest() != artifact["plan"]["model_hash"] or model.issues:
        raise ValueError("The plan is stale; review and generate it again")
    draft = artifact["plan"]["draft"]
    reasons = validate_list(parse_reply(draft))
    if reasons:
        raise ValueError("The draft failed validation: " + "; ".join(reasons))
    return draft


def assembly_source(rid: str) -> dict:
    if not _ID.fullmatch(rid):
        raise ValueError("invalid drawing result id")
    return json.loads((RESULTS / f"{rid}.json").read_text(encoding="utf-8"))


def assembly_artifact(rid: str, attempt: str) -> dict:
    if not _ID.fullmatch(attempt):
        raise ValueError("invalid assembly attempt id")
    source = assembly_source(rid)
    artifact = json.loads((ASSEMBLIES / rid / f"{attempt}.json").read_text(encoding="utf-8"))
    plan = AssemblyPlan.model_validate(artifact["plan"])
    if artifact["result_id"] != rid or plan.source_hash != digest(source):
        raise ValueError("The drawing source changed; reread and review the BOM")
    # Asset availability is checked again, rather than reusing an old status.
    artifact["blockers"] = validate_plan(plan, MODELS)
    artifact["status"] = "needs_information" if artifact["blockers"] else "ready_for_approval"
    return artifact


def save_assembly(rid: str, plan: AssemblyPlan, extracted: dict, harness: dict | None = None, review_notes=None) -> dict:
    attempt = uuid.uuid4().hex[:12]
    blockers = validate_plan(plan, MODELS)
    artifact = {"id": attempt, "result_id": rid, "plan": plan.model_dump(), "extracted": extracted,
                "status": "needs_information" if blockers else "ready_for_approval", "blockers": blockers, "approved": False}
    if harness is not None:
        artifact["harness"] = harness
    if review_notes:
        artifact["review_notes"] = review_notes
    write_json(ASSEMBLIES / rid / f"{attempt}.json", artifact)
    write_json(ASSEMBLIES / rid / "latest.json", artifact)
    return artifact


def assembly_read_result(rid: str, llm_name=None, client=None) -> dict:
    from app.llm import make_client
    source = assembly_source(rid)
    attempt = uuid.uuid4().hex[:12]
    with trace.run(attempt, RUNS / attempt, save_files=config.TRACE_FILES, drawing_result=rid, workflow="assembly_extraction") as tr:
        llm = _Counting(client if client is not None else make_client(llm_name or source.get("llm") or config.WORKER_LLM_PROVIDER, reasoning_effort=config.EXTRACTION_REASONING_EFFORT))
        pictures = {p["no"]: picture for p in source["pages"] if (picture := default_cache().get_blob(p["sha"])) is not None}
        supervisor = Orchestrator(extraction=ExtractionAgent(llm))
        try:
            plan = supervisor.read_bom(source, pictures)
        except LLMError as ex:
            ex.run_id = attempt
            raise
        artifact = save_assembly(rid, plan, plan.model_dump(), supervisor.harness.snapshot())
        tr.event("assembly", "saved", attempt=artifact["id"], status=artifact["status"])
        return artifact


def assembly_review_result(rid: str, attempt: str, edited: dict, review_notes=None) -> dict:
    latest = ASSEMBLIES / rid / "latest.json"
    if latest.is_file() and json.loads(latest.read_text(encoding="utf-8"))["id"] != attempt:
        raise ValueError("The assembly review changed in another request. Reopen the latest review before saving.")
    prior = assembly_artifact(rid, attempt)
    plan = AssemblyPlan.model_validate(edited)
    if plan.source_hash != prior["plan"]["source_hash"]:
        raise ValueError("Reviewed assembly belongs to different drawing evidence")
    if review_notes is not None and (not isinstance(review_notes, list) or len(review_notes) > 200 or any(not isinstance(n, str) or not n.strip() or len(n) > 2000 for n in review_notes)):
        raise ValueError("Assembly clarification notes must be nonempty source corrections")
    return save_assembly(rid, plan, prior["extracted"], prior.get("harness"), [*prior.get("review_notes", []), *(review_notes or [])])


PART_LISTS = config.PROJECT_ROOT / "storage/parts"


def parts_overview(rid: str) -> dict:
    """Parts on the sheet, each with its latest build list, and whether SolidWorks can build here."""
    from app.web.parts import detect_parts, latest_lists, solidworks_status
    result = result_with_design(rid)
    lists = latest_lists(PART_LISTS, rid)
    parts = [{**{k: v for k, v in p.items() if k != "views"}, "views": [{"page": v["page"], "no": v["no"], "label": v["label"]} for v in p["views"]],
              "list": lists.get(p["id"])} for p in detect_parts(result)]
    batch = load_batch(rid)
    if not (batch and batch["id"] in _ACTIVE):
        start_lists_early(rid)                                                    # the SolidWorks page is open: get the build lists ready
    if batch and batch["phase"] in ("preparing", "resolving", "building", "assembling") and batch["id"] not in _ACTIVE:
        batch["phase"] = "interrupted"                                            # the server restarted mid-run: offer to start again
    if batch:                                                                     # live status of every part job the batch started
        for item in batch["items"]:
            if item.get("job_id"):
                try:
                    item["job"] = WORKFLOW.status(item["job_id"])
                except (OSError, ValueError):
                    pass
    assembly = None
    latest_asm = ASSEMBLIES / rid / "latest.json"
    if latest_asm.is_file():
        assembly = json.loads(latest_asm.read_text(encoding="utf-8"))
        if (batch or {}).get("assembly", {}).get("job_id"):
            try:
                assembly["job"] = WORKFLOW.status(batch["assembly"]["job_id"])
            except (OSError, ValueError):
                pass
    return {"result_id": rid, "parts": parts, "solidworks": solidworks_status(), "batch": batch, "assembly": assembly}


# ---------------- "Build everything": prepare every build list, ONE human approval, then build part after part
_BATCH_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="cad-batch")       # one SolidWorks session: one build at a time
_PREP_POOL = ThreadPoolExecutor(max_workers=3, thread_name_prefix="build-lists")      # AI work for other drawings must not wait behind a build
_BATCH_LOCK = threading.Lock()
_PREP_WORKERS = 4                         # build lists are independent model calls (45-135 s each): write them side by side
_EARLY: dict = {}                         # (result id, part id) -> Future: a build list started BEFORE the button was pressed
_EARLY_LOCK = threading.Lock()


def start_lists_early(rid: str) -> None:
    """Write every missing build list in the background as soon as the measurements are approved (and when the SolidWorks page opens), so
    "Build in SolidWorks" finds them ready: writing one takes 1.5-3 minutes (one high-effort model call). Nothing is built; never raises."""
    try:
        from app.web.parts import detect_parts, latest_lists
        result = result_with_design(rid)
        if any("human review required" in q or "confirm this" in q for q in result["drawing_model"].get("issues", [])):
            return                                                               # not approved yet: create_part_list would refuse
        lists = latest_lists(PART_LISTS, rid)
        for part in detect_parts(result):
            key = (rid, part["id"])
            with _EARLY_LOCK:
                if part["id"] in lists or (key in _EARLY and not _EARLY[key].done()):
                    continue
                if key in _EARLY and _EARLY[key].exception() is not None:
                    continue                                                     # it failed once: the button writes it (and shows why)
                _EARLY[key] = _PREP_POOL.submit(create_part_list, rid, part["id"])
    except Exception:                                                            # noqa: BLE001 - an early start is only a head start
        pass


def _early_list(rid: str, part_id: str):
    """The build list an early start is writing for this part (waits for it), or None."""
    with _EARLY_LOCK:
        future = _EARLY.get((rid, part_id))
    if future is None:
        return None
    try:
        return future.result()
    except Exception:                                                            # noqa: BLE001 - the flow then writes it itself
        return None
_ACTIVE = set()                           # batch ids running in THIS server process; a batch left "running" by a restart is interrupted


def _batch_path(rid):
    if not _ID.fullmatch(rid):
        raise ValueError("invalid drawing result id")
    return PART_LISTS / rid / "batch.json"


def load_batch(rid):
    path = _batch_path(rid)
    return read_json(path) if path.is_file() else None


def _save_batch(rid, batch):
    batch["updated"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    write_json(_batch_path(rid), batch)


def start_batch(rid, llm_name=None):
    """Step 1 of "Build everything": write a build list for every part that has none (AI), then wait for the human's single approval."""
    from app.web.parts import detect_parts, latest_lists
    result = result_with_design(rid)
    if any("human review required" in q or "confirm this" in q for q in result["drawing_model"].get("issues", [])):
        raise ValueError("Approve the measurements on the Review step first")
    with _BATCH_LOCK:
        current = load_batch(rid)
        if current and current.get("phase") in ("preparing", "building") and current["id"] in _ACTIVE:
            return current
        lists = latest_lists(PART_LISTS, rid)
        items = [{"part_id": p["id"], "name": p["name"], "status": "listed" if lists.get(p["id"]) else "to_prepare"} for p in detect_parts(result)]
        batch = {"id": uuid.uuid4().hex[:12], "result_id": rid, "phase": "preparing", "items": items, "llm": llm_name}
        _save_batch(rid, batch)
        _ACTIVE.add(batch["id"])
    _PREP_POOL.submit(_prepare_batch, rid, batch["id"], llm_name)
    return batch


_DOUBTS_ONLY = re.compile(r"^needs_human is not empty|^uncertain items")


def _only_doubts(art) -> bool:
    """The list has 3D steps and nothing blocks it but the AI's questions / assumed sizes: confirming it is enough."""
    return bool(art and art["draft"].get("items")) and art["check"]["status"] == "needs_information" \
        and all(_DOUBTS_ONLY.search(b) for b in art["check"]["blocking"])


DECIDE = ("Decide this yourself, now: look again at EVERY view of the drawing and the dimension text printed near it (a size is often "
          "printed beside the view, in a section or a detail). Use the printed value when it is there; otherwise choose the most sensible value "
          "from the parts it fits and the views' proportions, mark it ASSUMED and say why. Do not ask again.")


def _ai_decides(art) -> list[dict]:
    return [{"question": q, "answer": DECIDE} for q in (art or {}).get("draft", {}).get("needs_human", [])]


def _decide_doubts(rid: str, part_id: str, llm_name, art: dict) -> dict:
    """The AI answers its own questions by looking at the drawing again (one edit of the list), then the list is confirmed. Before this,
    'AI decides' only confirmed the assumptions as written (an engine's ring stayed a 'catalogue' Ø100 while Ø85 / Ø79 were printed)."""
    if art["draft"].get("needs_human"):
        try:
            again = create_part_list(rid, part_id, llm_name, answers=_ai_decides(art))
            if again["draft"].get("items") and (again["check"]["status"] == "ready" or _only_doubts(again)):
                art = again
        except Exception:                                                        # noqa: BLE001 - the earlier list is still confirmed
            pass
    return art if art["check"]["status"] == "ready" else confirm_part_list(rid, part_id, _ai_decides(art))


def resolve_with_ai(rid, part_ids, llm_name=None):
    """The designer handed every doubt of these parts to the AI. A list that only waits on its questions / assumed sizes is confirmed at once
    (no model call); the others are rewritten by the AI in the background, side by side, and confirmed as written. The build still waits for
    the designer's approval."""
    from app.web.parts import detect_parts, latest_lists
    result = result_with_design(rid)
    lists = latest_lists(PART_LISTS, rid)
    known = {p["id"]: p for p in detect_parts(result)}
    wanted = [pid for pid in part_ids if pid in known]
    if not wanted:
        raise ValueError("None of those parts is on this drawing")
    rewrite = []
    for pid in wanted:
        art = lists.get(pid)
        if _only_doubts(art):
            _decide_doubts(rid, pid, llm_name, art)
        elif not (art and art["check"]["status"] == "ready"):
            rewrite.append(pid)
    with _BATCH_LOCK:
        current = load_batch(rid)
        if current and current.get("phase") in ("preparing", "building") and current["id"] in _ACTIVE:
            raise ValueError("Build lists are being written already: wait for them to finish")
        if not rewrite:
            batch = {**{k: v for k, v in (current or {"id": uuid.uuid4().hex[:12], "result_id": rid, "items": [], "llm": llm_name}).items()
                        if k != "error"}, "phase": "awaiting_approval"}                  # an old run's error is not this batch's
            batch["items"] = [{"part_id": p["id"], "name": p["name"], "status": "listed"} for p in known.values()]
            _save_batch(rid, batch)
            return batch
        items = [{"part_id": p["id"], "name": p["name"], **({"status": "to_prepare", "ai_decides": True, "answers": _ai_decides(lists.get(p["id"]))}
                                                             if p["id"] in rewrite else {"status": "listed"})} for p in known.values()]
        batch = {"id": uuid.uuid4().hex[:12], "result_id": rid, "phase": "preparing", "items": items, "llm": llm_name}
        _save_batch(rid, batch)
        _ACTIVE.add(batch["id"])
    _PREP_POOL.submit(_prepare_batch, rid, batch["id"], llm_name)
    return batch


def _prepare_batch(rid, bid, llm_name):
    batch = load_batch(rid)

    def one(item):
        with _BATCH_LOCK:
            item["status"] = "preparing"
            _save_batch(rid, batch)
        try:
            if item.get("ai_decides"):                                           # the designer handed this part's doubts to the AI
                art = create_part_list(rid, item["part_id"], llm_name, answers=item.get("answers"), work_it_out=True)
                wrong = [b for b in art["check"]["blocking"] if not _DOUBTS_ONLY.search(b)]
                if wrong or not art["draft"].get("items"):                       # the checker refused the geometry: one retry with its words
                    fix = [{"question": "The offline checker refused your last build list. Fix exactly this and keep everything else",
                            "answer": "; ".join(wrong) or "the list had no 3D steps"}]
                    art = create_part_list(rid, item["part_id"], llm_name, answers=(item.get("answers") or []) + fix, work_it_out=True)
                if _only_doubts(art):                                            # it was just rewritten WITH the decide answers: confirm
                    confirm_part_list(rid, item["part_id"], _ai_decides(art))
            else:
                create_part_list(rid, item["part_id"], llm_name)
            done = {"status": "listed"}
        except Exception as ex:                                                  # noqa: BLE001 - recorded per part; the batch goes on
            done = {"status": "list_failed", "detail": f"{type(ex).__name__}: {ex}"}
        with _BATCH_LOCK:
            item.update(done)
            _save_batch(rid, batch)
    try:
        with ThreadPoolExecutor(max_workers=_PREP_WORKERS, thread_name_prefix="build-list") as pool:
            list(pool.map(one, [it for it in batch["items"] if it["status"] == "to_prepare"]))
        with _BATCH_LOCK:
            batch["phase"] = "awaiting_approval"
            _save_batch(rid, batch)
    finally:
        _ACTIVE.discard(bid)


def approve_batch(rid, bid, accepted):
    """Step 2: the human approved the summary (one click). Build every ready part, one after the other. accepted: {part_id: [gap ids]}."""
    from app.web.parts import latest_lists, solidworks_status
    with _BATCH_LOCK:
        batch = load_batch(rid)
        if not batch or batch["id"] != bid or batch["phase"] != "awaiting_approval":
            raise ValueError("This build summary changed. Refresh it before approving.")
        sw = solidworks_status()
        if not sw["ready"]:
            raise ValueError(f"SolidWorks is not ready: {sw['detail']}")
        lists = latest_lists(PART_LISTS, rid)
        for item in batch["items"]:
            art = lists.get(item["part_id"])
            if not art:
                continue
            if art["check"]["status"] != "ready":
                item.update(status="not_buildable", detail="; ".join(art["check"]["blocking"]))
                continue
            gaps = [u["id"] for u in art["check"]["unsupported"]]
            if set(gaps) - set((accepted or {}).get(item["part_id"], [])):
                item.update(status="not_approved", detail="Its not-modelled items were not accepted")
                continue
            item.update(status="queued", list_id=art["id"], accepted_gaps=gaps)
        batch["phase"] = "building"
        _save_batch(rid, batch)
        _ACTIVE.add(bid)
    _BATCH_POOL.submit(_build_batch, rid, bid)
    return batch


_BUILT = ("awaiting_review", "accepted", "exported")


def _finished(rid: str) -> bool:
    """Every part of this drawing is built and, for several parts, the assembly is built with none left out: nothing to do again."""
    batch = load_batch(rid) or {}
    items = batch.get("items") or []
    if batch.get("phase") != "done" or not items or not all(i.get("job_id") and _job_phase(i["job_id"]) in _BUILT for i in items):
        return False
    if len(items) == 1:
        return True
    asm = batch.get("assembly") or {}
    if asm.get("status") not in _BUILT or not asm.get("job_id") or _job_phase(asm["job_id"]) not in _BUILT:
        return False
    latest = ASSEMBLIES / rid / "latest.json"
    return not (latest.is_file() and read_json(latest).get("left_out"))


def _finished_twin(rid: str, result: dict) -> str | None:
    """The newest OTHER result of the same drawing (identical page images) that is finished: its builds are reused instead of building
    the same parts and assembly again (an upload of a drawing built before waited many minutes for what was already on disk)."""
    pages = [p.get("sha") for p in result.get("pages", [])]
    if not pages or not all(pages):
        return None
    best = None
    for path in (config.PROJECT_ROOT / "storage/web").glob("*.json"):
        other = path.stem
        if other == rid or not _ID.fullmatch(other):
            continue
        try:
            if [p.get("sha") for p in read_json(path).get("pages", [])] != pages or not _finished(other):
                continue
        except (OSError, ValueError):
            continue
        stamp = _batch_path(other).stat().st_mtime
        if best is None or stamp > best[0]:
            best = (stamp, other)
    return best[1] if best else None


def _adopt_assemblies(rid: str):
    """Copied assembly plans carry the twin's result id and source fingerprint, which assembly_artifact refuses ("The drawing source
    changed"): stamp them with this result's, since the twin has the identical page images."""
    source_hash = digest(assembly_source(rid))
    for f in (ASSEMBLIES / rid).glob("*.json"):
        artifact = read_json(f)
        if isinstance(artifact.get("plan"), dict):
            artifact["result_id"] = rid
            artifact["plan"]["source_hash"] = source_hash
            write_json(f, artifact)


def _reuse_twin(rid: str, twin: str) -> dict:
    """Copy the twin's build lists, view map, fits, part builds and assembly into this result (the built jobs are shared, not rebuilt)."""
    import shutil
    for src_root in (PART_LISTS, ASSEMBLIES):
        src, dst = src_root / twin, src_root / rid
        if src.is_dir():
            dst.mkdir(parents=True, exist_ok=True)
            for f in src.iterdir():
                if f.is_file() and f.name != "batch.json":
                    shutil.copy2(f, dst / f.name)
    _adopt_assemblies(rid)
    batch = {**load_batch(twin), "id": uuid.uuid4().hex[:12], "result_id": rid, "reused_from": twin, "flow": "one_button"}
    batch.pop("error", None)                                                    # the twin's old error is not this result's
    _save_batch(rid, batch)
    return batch


def _step_and_meta(job_id: str):
    """The job's exported STEP (bytes) and the SolidWorks record written beside it (bbox_mm, volume_mm3); (None, None) before the export."""
    try:
        path = WORKFLOW.artifact(job_id, "STEP")
        step = path.read_bytes()
    except (ValueError, OSError, KeyError):
        return None, None
    try:
        return step, json.loads(path.with_suffix(".meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return step, None                                                       # an export made before the record existed


def cam_action(body: dict, llm_name=None) -> dict:
    """The Machining panel's actions. Generating runs the AI planner and the geometry engine (tens of seconds); everything else is quick."""
    from app.cam import db as cam_db, gcode as cam_gcode, service as cam
    action = body.get("action")
    rid, part = str(body.get("result_id", "")), str(body.get("part_id", ""))
    if action == "generate":                                                  # runs in the background: the panel follows its progress
        from app.cam import agents as cam_agents
        return {"job": cam_agents.start(rid, part, machine_id=body.get("machine_id") or None, material_id=body.get("material_id") or None,
                                        use_ai=body.get("use_ai", True) is not False, llm_name=llm_name, choice=body.get("choice"))}
    if action == "save":
        return cam.save_edit(rid, part, body.get("code"), int(body.get("base_version") or 0), str(body.get("note", ""))[:300])
    if action == "check":                                                      # the code as typed, not saved yet
        p = cam_db.program(rid, part)
        m = cam_db.machine(str(body.get("machine_id") or (p or {}).get("machine_id") or ""))
        code = body.get("code")
        if not isinstance(code, str) or len(code) > 2_000_000:
            raise ValueError("Send the program text (up to 2 MB)")
        return {"check": cam_gcode.read(code, m, (p or {}).get("plan"))}
    if action == "fusion_push":                                                # send the part to the running Fusion (its add-in watches the inbox)
        from app.cam import fusion as cam_fusion
        prog = cam_db.program(rid, part, int(body.get("version") or 0))
        if not prog:
            raise ValueError("No such program version")
        step, meta = _step_and_meta(prog["job_id"])
        return {"fusion_job": cam_fusion.push(prog, step, meta)}
    if action == "approve":
        return cam.approve(rid, part, int(body.get("version") or 0), str(body.get("who", "")))
    if action == "machine_save":
        return {"machine": cam_db.save_machine(body.get("machine"), body.get("id") or None), "machines": cam_db.machines()}
    if action == "machine_delete":
        return {**cam_db.delete_machine(str(body.get("id", ""))), "machines": cam_db.machines()}
    if action == "tool_save":
        return {"tool": cam_db.save_tool(body.get("tool"), body.get("id") or None), "tools": cam_db.tools()}
    if action == "tool_delete":
        return {**cam_db.delete_tool(str(body.get("id", ""))), "tools": cam_db.tools()}
    raise ValueError("Unknown machining action")


def build_in_solidworks(rid, llm_name=None, again=False):
    """THE button: one uninterrupted flow for the whole drawing. The designer settled the doubts on the Review page and pressed it, which is
    the approval: build lists for every part (AI) -> the AI decides any remaining doubt -> every part is built in SolidWorks (one already
    built from the same list is reused, not rebuilt) -> when several parts were built, they are placed and built as ONE assembly."""
    from app.web.parts import detect_parts, solidworks_status
    result = result_with_design(rid)
    if any("human review required" in q or "confirm this" in q for q in result["drawing_model"].get("issues", [])):
        raise ValueError("Approve the measurements on the Review step first")
    with _BATCH_LOCK:
        current = load_batch(rid)
        if current and current.get("phase") in ("preparing", "resolving", "building", "assembling") and current["id"] in _ACTIVE:
            return current
        if not again and _finished(rid):                                        # already built: shown at once, not built again
            return current
        twin = None if again else _finished_twin(rid, result)
        if twin:                                                                # the same drawing was built before: reuse it
            return _reuse_twin(rid, twin)
    sw = solidworks_status()
    if not sw["ready"]:
        raise ValueError(f"SolidWorks is not ready: {sw['detail']}")
    with _BATCH_LOCK:
        current = load_batch(rid)
        if current and current.get("phase") in ("preparing", "resolving", "building", "assembling") and current["id"] in _ACTIVE:
            return current
        previous = {i["part_id"]: i for i in (current or {}).get("items", [])}
        items = []
        for p in detect_parts(result):
            old = previous.get(p["id"], {})
            items.append({"part_id": p["id"], "name": p["name"], "status": "to_prepare",
                          **({"job_id": old["job_id"], "built_list": old.get("list_id")} if old.get("job_id") else {})})
        batch = {"id": uuid.uuid4().hex[:12], "result_id": rid, "phase": "preparing", "items": items, "llm": llm_name, "flow": "one_button",
                 "again": bool(again)}               # "again": every part is built anew in SolidWorks, none reused
        _save_batch(rid, batch)
        _ACTIVE.add(batch["id"])
    _PREP_POOL.submit(_one_flow, rid, batch["id"], llm_name)
    return batch


def _one_flow(rid, bid, llm_name):
    from app.web.parts import latest_lists
    batch = load_batch(rid)

    def save(**kw):
        with _BATCH_LOCK:
            batch.update(kw)
            _save_batch(rid, batch)

    def mark(item, **kw):
        with _BATCH_LOCK:
            item.update(kw)
            _save_batch(rid, batch)

    try:
        def one(item):                                                   # a ready build list for this part, whatever it takes
            mark(item, status="preparing")
            try:
                art = latest_lists(PART_LISTS, rid).get(item["part_id"]) or _early_list(rid, item["part_id"])
                if not art:
                    art = create_part_list(rid, item["part_id"], llm_name)
                elif art["check"]["status"] == "ready" and art["draft"].get("items"):
                    # checked when it was written: the checker's rules may have grown since (a pin at a web's box centre). A list that fails
                    # them now is edited by the AI with the checker's exact words (the earlier list is kept as the base), not rewritten
                    from app.web.parts import _check
                    fresh = _check(art["draft"])
                    if fresh["status"] != "ready":
                        art = create_part_list(rid, item["part_id"], llm_name, answers=[
                            {"question": "The offline checker refused your build list. Fix exactly this and keep everything else",
                             "answer": "; ".join(fresh["blocking"])[:3000]}])
                if art["check"]["status"] != "ready":
                    if _only_doubts(art):
                        art = _decide_doubts(rid, item["part_id"], llm_name, art)
                    else:
                        art = create_part_list(rid, item["part_id"], llm_name, answers=_ai_decides(art), work_it_out=True)
                        wrong = [b for b in art["check"]["blocking"] if not _DOUBTS_ONLY.search(b)]
                        if wrong or not art["draft"].get("items"):           # the checker refused it: one retry with its words
                            fix = [{"question": "The offline checker refused your last build list. Fix exactly this and keep everything else",
                                    "answer": "; ".join(wrong) or "the list had no 3D steps"}]
                            art = create_part_list(rid, item["part_id"], llm_name, answers=_ai_decides(art) + fix, work_it_out=True)
                        if _only_doubts(art):                                    # rewritten WITH the decide answers already: confirm
                            art = confirm_part_list(rid, item["part_id"], _ai_decides(art))
                if art["check"]["status"] == "ready":
                    mark(item, status="listed", list_id=art["id"], accepted_gaps=[u["id"] for u in art["check"]["unsupported"]])
                else:
                    mark(item, status="not_buildable", detail="; ".join(art["check"]["blocking"])[:600])
            except Exception as ex:                                              # noqa: BLE001 - recorded per part; the flow goes on
                mark(item, status="list_failed", detail=f"{type(ex).__name__}: {ex}"[:600])

        with ThreadPoolExecutor(max_workers=_PREP_WORKERS, thread_name_prefix="one-flow") as pool:
            list(pool.map(one, batch["items"]))
        for item in batch["items"]:                                              # built before from the same list: keep it, do not rebuild
            if item["status"] == "listed":
                if not batch.get("again") and item.get("job_id") and item.get("built_list") == item["list_id"] and _job_phase(item["job_id"]) in _BUILT:
                    mark(item, status=_job_phase(item["job_id"]), detail="built earlier from the same build list")
                else:
                    mark(item, status="queued")
        save(phase="building")
        _BATCH_POOL.submit(_build_each_then_assemble, rid, bid, llm_name)
    except Exception as ex:                                                      # noqa: BLE001
        save(phase="done", error=f"{type(ex).__name__}: {ex}"[:600])
        _ACTIVE.discard(bid)


def _job_phase(jid):
    try:
        return WORKFLOW.status(jid)["phase"]
    except (OSError, ValueError, KeyError):
        return None


def _build_each_then_assemble(rid, bid, llm_name):
    try:
        _build_each(rid)
        batch = load_batch(rid)
        for item in batch["items"]:
            if item.get("job_id") and item.get("list_id"):
                item["built_list"] = item["list_id"]
        _save_batch(rid, batch)
        built = [i for i in batch["items"] if i.get("job_id") and _job_phase(i["job_id"]) in _BUILT]
        if len(built) > 1:                                                       # several parts: one SolidWorks file for the whole drawing
            with _BATCH_LOCK:
                batch = load_batch(rid); batch["phase"] = "assembling"; batch["assembly"] = {"status": "placing"}; _save_batch(rid, batch)
            try:
                _assemble_with_repairs(rid, llm_name)
            except Exception as ex:                                              # noqa: BLE001 - the parts stay built
                with _BATCH_LOCK:
                    batch = load_batch(rid)
                    batch["assembly"] = {**batch.get("assembly", {}), "status": "build_failed", "detail": f"{type(ex).__name__}: {ex}"[:2000]}
                    _save_batch(rid, batch)
        with _BATCH_LOCK:
            batch = load_batch(rid); batch["phase"] = "done"; _save_batch(rid, batch)
    finally:
        _ACTIVE.discard(bid)


ASSEMBLY_BUILDS = 5          # SolidWorks assembly builds per drawing in one run: the first, then up to four after repairs
PART_FIXES = 3               # automatic corrections per part (one repair can expose the next: a cavity cut took the pin bore with it)


def _assembly_note(rid, **fields):
    with _BATCH_LOCK:
        batch = load_batch(rid)
        batch["assembly"] = {**batch.get("assembly", {}), **fields}
        _save_batch(rid, batch)


def _correct_part(rid: str, part_id: str, message: str, llm_name=None) -> str:
    """The SolidWorks agent corrects one built part (it edits the saved part, as a designer's chat correction does). An edit can only ADD
    features: when the agent adds nothing (a turned piston's ring grooves are in its base revolve profile: widening them means changing the
    base), the part's build list is corrected by the AI instead and the part is built again. Returns what happened."""
    batch = load_batch(rid) or {}
    item = next((i for i in batch.get("items", []) if i.get("part_id") == part_id and i.get("job_id")), None)
    if item is None:
        return f"{part_id}: no built job to correct"
    try:                                                                        # one part's failed repair never stops the assembly loop
        # the last assembly build leaves its unsaved assembly open, and a part edit or build refuses to start beside it (a rod's rebuild
        # stopped on "unexpected documents are open: Assem5"): close this app's own leftovers first, never anyone else's
        from app.agent.review import close_saved_app_documents
        close_saved_app_documents()
        rec = WORKFLOW.status(item["job_id"])
        if rec.get("phase") != "awaiting_review":
            return f"{item['name']}: not correctable while {rec.get('phase')}"
        out = WORKFLOW.action(item["job_id"], rec["revision"], "correct", message=message, review_hash=rec.get("review_hash"))
        if (out.get("agent_reply") or {}).get("added"):
            return f"{item['name']}: corrected in SolidWorks ({len(out['agent_reply']['added'])} feature(s) added)"
        return _rebuild_part(rid, part_id, message, llm_name, (out.get("agent_reply") or {}).get("says", ""))
    except Exception as ex:                                                     # noqa: BLE001 - logged in the repairs, the loop goes on
        return f"{item['name']}: correction failed: {type(ex).__name__}: {ex}"[:400]


def _rebuild_part(rid: str, part_id: str, message: str, llm_name=None, why: str = "", question: str | None = None) -> str:
    """The build list is corrected by the AI (the earlier list is its base, the correction is the designer-style answer), then the part is
    built again as a new job; the batch item then points at the new build."""
    answer = message + (f"\nThe SolidWorks agent could not do it by adding features: {why}" if why else "")
    art = create_part_list(rid, part_id, llm_name, answers=[{"question": question or ("The assembly check found that the built part does not fit "
                                                             "the parts it is assembled with. Correct the build list so it does; keep every other item"),
                                                             "answer": answer[:3000]}])
    name = art.get("part", {}).get("name", part_id)
    if art["check"]["status"] != "ready" and _only_doubts(art):                 # as the one-button flow: the AI decides its own questions
        art = _decide_doubts(rid, part_id, llm_name, art)
    if art["check"]["status"] != "ready":
        return f"{name}: the corrected build list was refused: {'; '.join(art['check']['blocking'])[:300]}"
    from app.agent.review import close_saved_app_documents
    close_saved_app_documents()                                                 # the edit before it may have left its part open
    job = WORKFLOW.create(rid, art["id"])
    _hand_drawing_to_agent(rid, part_id, job["id"])
    job = _no_pause(WORKFLOW.action(job["id"], job["revision"], "build", accepted_gaps=[u["id"] for u in art["check"]["unsupported"]]))
    with _BATCH_LOCK:
        batch = load_batch(rid)
        for item in batch["items"]:
            if item["part_id"] == part_id and job["phase"] in _BUILT:
                item.update(job_id=job["id"], list_id=art["id"], built_list=art["id"], status=job["phase"], detail="rebuilt so it fits")
        _save_batch(rid, batch)
    return f"{name}: rebuilt from a corrected build list ({job['phase']})"


def _assemble_with_repairs(rid: str, llm_name=None) -> None:
    """Assemble the built parts, and repair what stops the assembly, with no designer in between:
    - a part that does not match a fit (no bore of the shared diameter, a groove narrower than its ring) is corrected by the SolidWorks agent
      BEFORE the assembly is built, and measured again;
    - copies of one part that share space are placed again before SolidWorks (in assemble_parts);
    - after a SolidWorks build that reports overlaps, the placement is redone with the overlaps (assemble_parts feeds them back), and a pair
      that overlaps where a cavity fit says the host gives room, or overlaps AGAIN after the placement was redone, has its host part corrected.
    At most ASSEMBLY_BUILDS SolidWorks builds and PART_FIXES corrections per part; what is still wrong is left for the designer."""
    from collections import Counter
    from app.assembly.fits import correction, pair_fits, size_text
    from app.assembly.from_parts import approve
    from app.web.parts import detect_parts
    ensure_fits(rid, llm_name)                                                 # drawings whose lists were written before fits existed
    fits = load_fits(rid)
    names = {p["id"]: p["name"] for p in detect_parts(result_with_design(rid))}
    fixes, builds, overlapped, log = Counter(), 0, set(), []
    asked: dict[str, list[str]] = {}       # every problem each part was corrected for in this run: a rebuild from its list must keep
                                           # them all (a piston rebuilt for its pin bore lost the cavity an earlier edit had cut)

    def fix(pid, msgs):
        asked[pid] = [m for m in asked.get(pid, []) if m not in msgs] + list(msgs)
        log.append(_correct_part(rid, pid, correction(names.get(pid, pid), asked[pid]), llm_name)[:400])
        fixes[pid] += 1

    for _ in range(ASSEMBLY_BUILDS + 2 * PART_FIXES + 1):                       # a bound: every pass builds or corrects something
        _assembly_note(rid, status="placing", repairs=log[-20:])
        art = assemble_parts(rid, llm_name)
        wrong = {pid: msgs for pid, msgs in (art.get("fit_problems") or {}).items() if fixes[pid] < PART_FIXES}
        if wrong:
            for pid, msgs in wrong.items():
                _assembly_note(rid, status="correcting", detail=f"correcting {names.get(pid, pid)}: " + "; ".join(msgs)[:600], repairs=log[-20:])
                fix(pid, msgs)
            continue
        plan = approve(AssemblyPlan.model_validate(art["plan"]))
        saved = save_assembly(rid, plan, art.get("extracted", {}), art.get("harness"), art.get("review_notes"))
        for key in ("left_out", "problems", "frame", "fit_problems"):
            if key in art:
                saved[key] = art[key]
        write_json(ASSEMBLIES / rid / f"{saved['id']}.json", saved)
        write_json(ASSEMBLIES / rid / "latest.json", saved)
        if saved["blockers"]:
            _assembly_note(rid, status="not_buildable", detail="; ".join(saved["blockers"][:6])[:2000], repairs=log[-20:])
            return
        builds += 1
        _assembly_note(rid, status="building", attempt=saved["id"], build=builds, repairs=log[-20:])
        _build_assembly(rid, saved["id"])
        batch = load_batch(rid)
        over = _last_overlaps(batch) if (batch.get("assembly") or {}).get("status") == "needs_human" else None
        if not over or builds >= ASSEMBLY_BUILDS:
            if log:
                _assembly_note(rid, repairs=log[-20:])
            if saved.get("left_out") and (load_batch(rid).get("assembly") or {}).get("status") == "awaiting_review":
                # built, but without some parts: no overlap among the rest proves nothing about them (an engine "assembled cleanly"
                # without its pistons and rods). Never shown as a finished assembly.
                _assembly_note(rid, status="incomplete", detail="built WITHOUT: " + "; ".join(saved["left_out"])[:600])
            return
        part_of = {f"item-{pid}"[:40]: pid for pid in names}
        bom = {o["id"]: o["bom_id"] for o in plan.model_dump()["occurrences"]}
        volume, count = Counter(), Counter()
        for o in over["overlaps"]:
            a, b = part_of.get(bom.get(o["a"], "")), part_of.get(bom.get(o["b"], ""))
            if a and b and a != b:
                volume[frozenset((a, b))] += o["mm3"]
                count[frozenset((a, b))] += 1
        hosts: dict[str, list[str]] = {}
        for pair, mm3 in volume.items():
            a, b = sorted(pair)
            for f in pair_fits(fits, a, b):
                if f["kind"] == "cavity" or pair in overlapped:              # placement cannot help: the host must give room
                    guest = names.get(f["guest"], f["guest"])
                    hosts.setdefault(f["host"], []).append(
                        f"{guest} overlaps it by {mm3 / 1000:.1f} cm3 at the {f['kind']} fit: its {f['host_feature'] or 'seat'} must hold "
                        f"{guest}'s {f['guest_feature'] or 'fitting part'} ({size_text(f)})"
                        + (". Make that room: on a turned part (revolve_base) it is the INSIDE line of the half-section, a bore open at the "
                           "end the guest enters from (simplify what is not round, say so in unsupported); never leave it out"
                           + (f". Size it to the guest, no larger: a round bore of diameter {math.hypot(f['width'], f['diameter']):.0f} mm "
                              f"holds a {f['width']:g} x {f['diameter']:g} mm guest; the walls outside it must keep every other fit of this part "
                              f"(a pin bore through them). A bore as wide as the part cut the pin bore away"
                              if f.get("width") and f.get("diameter") else "")
                           if f["kind"] == "cavity" else "")
                        # a small overlap at a round fit whose diameters match: the fillet where the guest's cylinder meets its shoulder
                        # runs under the sharp edge of the host's bore (an engine's rods touched the crankpin fillets by 31 mm3 each)
                        + (". The diameters already match: this is the fillet at the end of the guest's cylinder reaching under the "
                           "sharp edge of the bore. Chamfer both edges of the bore (fillet_chamfer_edges) by a little more than that fillet"
                           if f["kind"] == "round" and mm3 / max(1, count[pair]) < 1000 else ""))
        overlapped |= set(volume)
        for host, msgs in hosts.items():
            if fixes[host] < PART_FIXES:
                _assembly_note(rid, status="correcting", detail=f"correcting {names.get(host, host)}: " + "; ".join(msgs)[:600], repairs=log[-20:])
                fix(host, msgs)
        log.append(f"assembly build {builds}: {len(over['overlaps'])} overlaps; placing again with them")
    _assembly_note(rid, repairs=log[-20:])


def _build_batch(rid, bid):
    try:
        _build_each(rid)
    finally:
        _ACTIVE.discard(bid)


def _general_tolerance(result: dict) -> str | None:
    """The ISO 2768 class the drawing names (title block / notes), or None (then ISO 2768-m is assumed and said so)."""
    from app.drawing.tolerance import general_class
    return general_class(json.dumps([p.get("read") for p in result.get("pages", [])], ensure_ascii=False))


def job_dimensions(jid: str, accuracy: float | None = None) -> dict:
    """Every built step's markers for the 3D review: where it is on the review mesh, its printed text, and drawing vs model numbers. The STL
    is written shifted into positive space, so each anchor is moved by (STL box min - model box min)."""
    record = WORKFLOW.load(jid)
    graph = record.get("graph") or {}
    report, finish = graph.get("report") or {}, graph.get("finish") or {}
    model_box, stl_box = (report.get("final") or {}).get("bbox_mm"), finish.get("stl_bbox_mm")
    shift = [s - m for s, m in zip(stl_box[0], model_box[0])] if model_box and stl_box else [0.0, 0.0, 0.0]
    from app.runner.measure import judged
    approved = graph.get("approved") or {}
    printed = {i["id"]: i.get("printed", "") for i in approved.get("items", [])}
    unit = approved.get("unit") or "mm"
    try:
        general = _general_tolerance(result_with_design(record["result_id"]))
    except (ValueError, OSError, KeyError):
        general = None
    out = []
    for it in report.get("items", []):
        meas = it.get("measured") or {}
        if not meas.get("anchor_mm"):
            continue
        checks = judged(meas.get("checks", []), printed.get(it["id"], ""), general, unit, accuracy)
        devs = [abs(c["deviation_pct"]) for c in checks if c.get("deviation_pct") is not None]
        verdicts = [c["within"] for c in checks if c.get("within") is not None]
        out.append({"id": it["id"], "feature": it["feature"], "status": it["status"], "printed": printed.get(it["id"], ""), "message": it.get("message", "")[:300],
                    "anchor": [a + s for a, s in zip(meas["anchor_mm"], shift)], "checks": checks,
                    "worst_pct": max(devs) if devs else None, "within": (all(verdicts) if verdicts else None)})
    worst = [f["worst_pct"] for f in out if f["worst_pct"] is not None]
    judged_all = [c for f in out for c in f["checks"] if c.get("within") is not None]
    return {"features": out, "worst_pct": max(worst) if worst else None, "checked": len(judged_all),
            "within": sum(1 for c in judged_all if c["within"]), "general_tolerance": general or "m (assumed)", "accuracy": accuracy}


def _no_pause(job, rounds=4):
    """Once a build has started nothing waits for the designer (the doubts were settled before it): the AI's own fix for a failed step is
    accepted, a failed model call is retried. Each loop is capped; what is still wrong after that is reported on the page, not asked."""
    for _ in range(rounds):
        nxt = {"awaiting_fix_approval": "approve_fix", "llm_failed": "retry_llm"}.get(job.get("phase"))
        if nxt is None:
            break
        job = WORKFLOW.action(job["id"], job["revision"], nxt)
    return job


def _build_each(rid):
    from app.agent.review import close_saved_app_documents
    batch = load_batch(rid)
    for item in batch["items"]:
        if item["status"] != "queued":
            continue
        item["status"] = "building"
        _save_batch(rid, batch)
        try:
            # the last run's assembly stays open in SolidWorks (unsaved), and a part build refuses to start beside it: an engine's piston
            # and rod were "not built" and the assembly went ahead without them. Close this app's own leftovers, never anyone else's.
            close_saved_app_documents()
            job = WORKFLOW.create(rid, item["list_id"])
            _hand_drawing_to_agent(rid, item["part_id"], job["id"])
            item["job_id"] = job["id"]                                           # the page shows this build's live progress
            _save_batch(rid, batch)
            job = WORKFLOW.action(job["id"], job["revision"], "build", accepted_gaps=item["accepted_gaps"])
            job = _no_pause(job)
            item.update(status=job["phase"], job_id=job["id"], detail=job.get("detail") or "")
        except Exception as ex:                                                  # noqa: BLE001
            item.update(status="build_failed", detail=f"{type(ex).__name__}: {ex}")
        _save_batch(rid, batch)
        if item["status"] in _BUILT and config.VERIFY_MODEL:
            _verify_and_correct(rid, item["part_id"], batch.get("llm"))
            batch = load_batch(rid)
    batch["phase"] = "done"
    _save_batch(rid, batch)


def _repair_by_code(rid: str, part_id: str, item: dict, rep: dict) -> bool:
    """The verifier's measured errors fixed directly in the build list (app.verify.repair) and the part built again. True when something
    was repaired and built; the errors the code could not place are left in rep["left_for_ai"] (marked when no list item makes them)."""
    from app.verify.repair import repair
    from app.web.parts import load_part_list, save_part_list
    if not rep.get("wrong") or not item.get("list_id"):
        return False
    art = load_part_list(PART_LISTS, rid, item["list_id"])
    if not art:
        return False
    new, applied, left = repair(art["draft"], rep["wrong"], rep.get("sheet") or {})
    rep["left_for_ai"] = left
    if not applied:
        return False
    fixed = save_part_list(PART_LISTS, rid, _part(result_with_design(rid), part_id), new, "repair")
    if fixed["check"]["status"] != "ready":
        return False
    print(f"repaired {rid}/{part_id} by code: {applied}")
    from app.agent.review import close_saved_app_documents
    close_saved_app_documents()
    job = WORKFLOW.create(rid, fixed["id"])
    _hand_drawing_to_agent(rid, part_id, job["id"])
    job = _no_pause(WORKFLOW.action(job["id"], job["revision"], "build", accepted_gaps=[u["id"] for u in fixed["check"]["unsupported"]]))
    with _BATCH_LOCK:
        batch = load_batch(rid)
        for it in batch["items"]:
            if it["part_id"] == part_id and job["phase"] in _BUILT:
                it.update(job_id=job["id"], list_id=fixed["id"], built_list=fixed["id"], status=job["phase"],
                          detail="repaired from the built model's measurements: " + "; ".join(applied)[:300])
        _save_batch(rid, batch)
    return job["phase"] in _BUILT


def _verify_and_correct(rid: str, part_id: str, llm_name=None) -> dict | None:
    """The verification agent: the built model is measured and compared with the drawing (app.verify.model_check). Every wrong dimension
    and shape difference goes back to the build-list writer, the part is built again, and verified again (config.VERIFY_ROUNDS times);
    the best version (fewest problems) is kept and its verification is shown with the part."""
    from app.verify import model_check as mc
    best, previous = None, set()
    try:
        result = result_with_design(rid)
        part = _part(result, part_id)
        for round_no in range(config.VERIFY_ROUNDS + 1):
            item = next(i for i in load_batch(rid)["items"] if i["part_id"] == part_id)
            job = item["job_id"]
            if _job_phase(job) not in _BUILT:
                break
            drawing = WORKFLOW.folder(job) / "drawing.png"
            from app.agent.playbook import for_result
            rep = mc.verify(WORKFLOW.artifact(job, "mesh"), drawing.read_bytes() if drawing.is_file() else None, result, part, llm_name,
                            notes=for_result(rid, part.get("name") or part_id))
            entry = {"job_id": job, "list_id": item.get("list_id"), "round": round_no, "summary": mc.summary(rep), "issues": rep["issues"],
                     "ok": rep["ok"], "wrong": rep["wrong"][:20], "differences": ((rep.get("check") or {}).get("differences") or [])[:10],
                     "checked": len((rep.get("check") or {}).get("dimensions") or [])}
            if best is None or entry["issues"] < best["issues"]:
                best = entry
            with _BATCH_LOCK:
                batch = load_batch(rid)
                for it in batch["items"]:
                    if it["part_id"] == part_id:
                        it["verification"] = {**best, "rounds": round_no + 1}
                _save_batch(rid, batch)
            if rep["ok"] or round_no == config.VERIFY_ROUNDS:
                break
            still = {d.get("text") for d in rep["wrong"]} & previous
            previous = {d.get("text") for d in rep["wrong"]}
            if _repair_by_code(rid, part_id, item, rep):                        # exact fixes from the measurements: no AI in between
                continue
            rep["wrong"] = rep.get("left_for_ai", rep["wrong"])
            _rebuild_part(rid, part_id, mc.feedback(rep, still), llm_name,
                          question="The verification of the BUILT model against the drawing found these differences. Correct the build list so "
                                   "the model matches the drawing exactly; keep every item that is right")
    except Exception as ex:                                                      # noqa: BLE001 - verification never breaks a build
        print(f"verification of {rid}/{part_id} stopped: {type(ex).__name__}: {ex}")
    if best:                                                                     # the best version stays the part's build
        with _BATCH_LOCK:
            batch = load_batch(rid)
            for it in batch["items"]:
                if it["part_id"] == part_id and it.get("job_id") != best["job_id"] and _job_phase(best["job_id"]) in _BUILT:
                    it.update(job_id=best["job_id"], list_id=best["list_id"], built_list=best["list_id"], status=_job_phase(best["job_id"]),
                              detail="kept the version that matches the drawing best")
            _save_batch(rid, batch)
    return best


def _add_round_faces(rid: str, built: list[dict]) -> None:
    """Each built part's cylinders in its own frame (app.assembly.from_parts.round_faces), read once from SolidWorks and cached next to the
    model asset: the placing AI puts bores on pins and crankpins from them instead of guessing from a bounding box (an engine's rods and caps
    came out inside the crankshaft). SolidWorks busy or absent: the placement goes on without them."""
    import asyncio
    from app.agent.execution import cad_execution
    from app.assembly.from_parts import round_faces
    from app.features.base import read_geometry
    from app.mcp_client import SolidWorksClient
    todo = []
    for p in built:
        cache = MODELS / f"{p['sha256']}.round.json"
        if cache.is_file():
            p["round_faces"] = json.loads(cache.read_text(encoding="utf-8"))
        else:
            todo.append((p, cache))
    if not todo:
        return

    async def read():
        async with SolidWorksClient() as sw:
            for p, cache in todo:
                opened = await sw.open_document(str(MODELS / f"{p['sha256']}.SLDPRT"))
                if not opened.ok:
                    continue
                faces, edges = await read_geometry(sw)
                p["round_faces"] = round_faces(faces, edges)
                write_json(cache, p["round_faces"])
                await sw.close_document(save=False)
    try:
        with cad_execution(ASSEMBLIES / rid, "read_part_round_faces", "round-faces"):
            asyncio.run(read())
    except Exception as ex:                                                     # noqa: BLE001 - placement without them still works
        print(f"round faces not read: {type(ex).__name__}: {str(ex)[:200]}")


def _last_overlaps(batch: dict) -> dict | None:
    """The last assembly build's overlapping components (> 1 mm3) and its placements: fed back to the placing AI."""
    jid = (batch.get("assembly") or {}).get("job_id")
    if not jid:
        return None
    try:
        record = WORKFLOW.load(jid)
    except (OSError, ValueError):
        return None
    graph = record.get("graph") or {}
    report = graph.get("report") or {}
    names = {v: k for k, v in (report.get("names") or {}).items()}
    found = [c for c in report.get("checks", []) if (c.get("readback") or {}).get("interferences")]
    if not found:
        return None
    overlaps = [{"a": names.get(i["components"][0], i["components"][0]), "b": names.get(i["components"][1], i["components"][1]),
                 "mm3": round(i.get("volume_m3", 0) * 1e9)} for i in found[-1]["readback"]["interferences"] if i.get("volume_m3", 0) * 1e9 > 1]
    previous = [{"id": o["id"], "origin": o["placement"]["translation"], "rotation_rows": o["placement"]["rotation"]}
                for o in (graph.get("approved") or {}).get("occurrences", []) if o.get("placement")]
    return {"overlaps": overlaps, "previous": previous} if overlaps else None


def _jobs_of(rid: str, kind: str):
    """(job folder, record) for every workflow job of this drawing of one kind ('part' / 'assembly')."""
    for state in (WORKFLOW.root / "jobs").glob("*/state.json"):
        try:
            record = json.loads(state.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if record.get("result_id") == rid and record.get("kind") == kind:
            yield state.parent, record


def _part_versions(rid: str) -> dict[str, list[dict]]:
    """{part id: [{sha256, source_name, bbox_mm, job, mtime}]}: every built version of each part of this drawing, from its part builds (the
    file each job holds now) and from earlier assembly plans (a version a later edit replaced is kept by its hash in the model store)."""
    from app.assembly.from_parts import built_part
    out: dict[str, dict[str, dict]] = {}
    part_of_list: dict[str, str | None] = {}
    for folder, record in _jobs_of(rid, "part"):
        attempt = record.get("attempt")
        if attempt not in part_of_list:
            art = (read_json(PART_LISTS / rid / f"{attempt}.json") if attempt and (PART_LISTS / rid / f"{attempt}.json").is_file() else {})
            part_of_list[attempt] = (art.get("part") or {}).get("id")
        pid = part_of_list[attempt]
        found = built_part(WORKFLOW.root / "jobs", folder.name) if pid else None
        if not found:
            continue
        sha = hashlib.sha256(found["path"].read_bytes()).hexdigest()
        if not (MODELS / f"{sha}.SLDPRT").is_file():
            import_model(found["path"].name, found["path"].read_bytes(), MODELS)
        write_json(MODELS / f"{sha}.bbox.json", found["bbox_mm"])
        out.setdefault(pid, {})[sha] = {"sha256": sha, "source_name": f"{sha}.SLDPRT", "bbox_mm": found["bbox_mm"], "job": folder.name,
                                        "mtime": (folder / "state.json").stat().st_mtime}
    for folder, record in _jobs_of(rid, "assembly"):
        for plan_file in folder.glob("private/*/plan.json"):
            try:
                plan = json.loads(plan_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            for m in plan.get("models", []):
                pid, sha = str(m.get("bom_id", ""))[5:], m.get("sha256", "")
                box = MODELS / f"{sha}.bbox.json"
                if pid and sha and sha not in out.get(pid, {}) and box.is_file() and (MODELS / f"{sha}.SLDPRT").is_file():
                    out.setdefault(pid, {})[sha] = {"sha256": sha, "source_name": f"{sha}.SLDPRT", "bbox_mm": read_json(box), "job": None,
                                                    "mtime": plan_file.stat().st_mtime}
    return {pid: list(v.values()) for pid, v in out.items()}


def _version_scores(rid: str, fits: list[dict]) -> dict[str, float]:
    """{part version hash: the least overlap (mm3) it was to blame for in any SolidWorks assembly build of this drawing}."""
    from app.assembly.versions import attributed, scores
    builds, used = [], []
    for folder, _record in _jobs_of(rid, "assembly"):
        for report_file in folder.glob("private/*/report.json"):
            try:
                report = json.loads(report_file.read_text(encoding="utf-8"))
                plan = json.loads((report_file.parent / "plan.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            checks = [c["readback"] for c in report.get("checks", []) if "interferences" in (c.get("readback") or {})]
            if not checks or not checks[-1].get("interference_complete", True):
                continue
            part = {m["sha256"]: str(m.get("bom_id", ""))[5:] for m in plan.get("models", [])}
            overlaps = []
            for i in checks[-1]["interferences"]:
                a, b = (c.rsplit("-", 1)[0] for c in i["components"][:2])
                if a in part and b in part:
                    overlaps.append((a, part[a], b, part[b], float(i.get("volume_m3", 0)) * 1e9))
            builds.append(attributed(overlaps, fits))
            used.append(set(part))
    return scores(builds, used)


def assemble_parts(rid: str, llm_name=None, client=None) -> dict:
    """"Assemble into one file": the parts the last batch built become the components; the AI drafts where each copy goes from the assembly
    views. Saved as the drawing's assembly plan, NOTHING confirmed: the designer approves it (approve_assembly) before it is built."""
    from app.assembly.assets import import_model
    from app.assembly.from_parts import built_part, copy_overlaps, draft_placements, plan_from_parts
    from app.llm import make_client
    from app.web.parts import assembly_views, detect_parts, part_sheet, whole_pages
    from app.assembly.fits import check_fits
    from app.assembly.versions import choose
    result = result_with_design(rid)
    batch = load_batch(rid) or {}
    known = {p["id"]: p for p in detect_parts(result)}
    fits = load_fits(rid)
    history = _part_versions(rid) if client is None else {}
    built, left_out, swapped = [], [], {}
    for item in batch.get("items", []):
        part = known.get(item["part_id"])
        found = built_part(WORKFLOW.root / "jobs", item["job_id"]) if item.get("job_id") else None
        if part is None:
            left_out.append(f"{item['name']}: not on the sheet")
            continue
        qty = part.get("quantity") if isinstance(part.get("quantity"), int) and part["quantity"] > 0 else 1
        base = {"id": part["id"], "name": part["name"], "item": part.get("item", ""), "quantity": qty}
        current = None
        candidates = []
        if found:
            asset = import_model(found["path"].name, found["path"].read_bytes(), MODELS)
            write_json(MODELS / f"{asset['sha256']}.bbox.json", found["bbox_mm"])
            current = asset["sha256"]
            candidates.append({**base, "bbox_mm": found["bbox_mm"], "sha256": current, "source_name": asset["source_name"],
                               "job": item["job_id"], "mtime": time.time()})
        for version in history.get(part["id"], []):                            # every other version this part ever had
            if version["sha256"] not in {c["sha256"] for c in candidates}:
                candidates.append({**base, **version})
        if not candidates:
            left_out.append(f"{item['name']}: not built")
            continue
        if len(candidates) > 1 and client is None:                              # each version measured against the fits
            _add_round_faces(rid, candidates)
        problems = {c["sha256"]: len(check_fits(fits, [c]).get(part["id"], [])) for c in candidates}
        best = choose(candidates, problems, _version_scores(rid, fits) if len(candidates) > 1 else {}, current)
        if best["sha256"] != current:
            swapped[item["part_id"]] = best.get("job")
        built.append({k: best[k] for k in ("id", "name", "item", "quantity", "bbox_mm", "sha256", "source_name", "job")})
    if swapped:                                                                 # the page and later repairs follow the version assembled
        with _BATCH_LOCK:
            b = load_batch(rid)
            for item in b["items"]:
                if item["part_id"] in swapped and swapped[item["part_id"]]:
                    item.update(job_id=swapped[item["part_id"]], detail="an earlier, better-fitting version is used")
            _save_batch(rid, b)
        batch = load_batch(rid)
    if not built:
        raise ValueError("No part has been built yet: build the parts first, then assemble them")
    if client is None:                                                          # (a test's scripted client: no SolidWorks)
        _add_round_faces(rid, built)
    fit_problems = check_fits(fits, built)                                     # {part id: what does not fit}, from the measured faces
    views = assembly_views(result)
    if not views:
        raise ValueError("The sheet has no assembly or section view to place the parts from")
    shas = {pg["no"]: pg["sha"] for pg in result["pages"]}
    page_png = lambda no: default_cache().get_blob(shas[no])
    # one or two sheets: the WHOLE sheet (the placing sizes sit on the part views: crank throws, journal spacing, rod length); more: the crops
    picture = (whole_pages(result, page_png) if len(result["pages"]) <= 2
               else part_sheet(result, {"name": "assembly", "views": views}, page_png))
    attempt = uuid.uuid4().hex[:12]
    with trace.run(attempt, RUNS / attempt, save_files=config.TRACE_FILES, drawing_result=rid, workflow="assembly_from_parts"):
        llm = client if client is not None else make_client(llm_name or result.get("llm") or config.WORKER_LLM_PROVIDER, reasoning_effort=config.CAD_REASONING_EFFORT)
        draft = draft_placements(llm, picture, built, _last_overlaps(batch), fits)
        unit = (result.get("drawing_model") or {}).get("unit") if (result.get("drawing_model") or {}).get("unit") in ("mm", "inch") else "mm"
        name = re.sub(r"[^A-Za-z0-9_-]+", "_", Path(str(result.get("name") or rid)).stem)[:60].strip("_") or "assembly"
        plan, problems = plan_from_parts(name, digest(assembly_source(rid)), unit, built, draft)
        crowded = copy_overlaps(plan, built)
        if crowded:                                                             # two copies of one part in one place: once more, before SolidWorks
            previous = [d.model_dump() for d in draft.placements]
            draft = draft_placements(llm, picture, built, {"overlaps": crowded, "previous": previous,
                                                           "how": "copies of the same part, from their measured boxes"}, fits)
            plan, problems = plan_from_parts(name, digest(assembly_source(rid)), unit, built, draft)
            if copy_overlaps(plan, built):
                problems.append(f"copies of one part still share space after a second placement: {copy_overlaps(plan, built)[:6]}")
    artifact = save_assembly(rid, plan, {"draft": draft.model_dump(), "frame": draft.frame}, review_notes=None)
    artifact.update(left_out=left_out, problems=problems, frame=draft.frame, fit_problems=fit_problems)
    write_json(ASSEMBLIES / rid / f"{artifact['id']}.json", artifact)
    write_json(ASSEMBLIES / rid / "latest.json", artifact)
    return artifact


def approve_assembly(rid: str, attempt: str) -> dict:
    """The designer approved the assembly plan: confirm it and build it in SolidWorks (background; progress in the batch file)."""
    from app.assembly.from_parts import approve
    from app.web.parts import solidworks_status
    art = assembly_artifact(rid, attempt)
    latest = json.loads((ASSEMBLIES / rid / "latest.json").read_text(encoding="utf-8"))
    if latest["id"] != attempt:
        raise ValueError("The assembly plan changed. Refresh it before approving.")
    sw = solidworks_status()
    if not sw["ready"]:
        raise ValueError(f"SolidWorks is not ready: {sw['detail']}")
    plan = approve(AssemblyPlan.model_validate(art["plan"]))
    saved = save_assembly(rid, plan, art.get("extracted", {}), art.get("harness"), art.get("review_notes"))
    for key in ("left_out", "problems", "frame"):
        if key in latest:
            saved[key] = latest[key]
    if saved["blockers"]:                                                       # before it replaces the latest plan: a retry would
        raise ValueError("The assembly cannot be built yet: " + "; ".join(saved["blockers"][:6]))   # only hear "the plan changed"
    write_json(ASSEMBLIES / rid / f"{saved['id']}.json", saved)
    write_json(ASSEMBLIES / rid / "latest.json", saved)
    with _BATCH_LOCK:
        batch = load_batch(rid) or {"id": uuid.uuid4().hex[:12], "result_id": rid, "items": [], "phase": "done"}
        batch["assembly"] = {"status": "building", "attempt": saved["id"]}
        _save_batch(rid, batch)
    _BATCH_POOL.submit(_build_assembly, rid, saved["id"])
    return saved


def _build_assembly(rid, attempt):
    try:
        job = WORKFLOW.create(rid, attempt)
        job = WORKFLOW.action(job["id"], job["revision"], "build")
        done = {"status": job["phase"], "job_id": job["id"], "detail": "; ".join(job.get("questions") or [])[:2000]}
    except Exception as ex:                                                      # noqa: BLE001 - recorded for the page
        done = {"status": "build_failed", "detail": f"{type(ex).__name__}: {ex}"[:2000]}
    with _BATCH_LOCK:
        batch = load_batch(rid)
        batch["assembly"] = {**batch.get("assembly", {}), **done}
        _save_batch(rid, batch)


def _part_picture(result: dict, part: dict) -> bytes:
    """The picture the AI reads for one part: the whole sheet when the drawing is that one part, else its views (or the assembly views)."""
    from app.web.parts import assembly_views, detect_parts, part_sheet, whole_pages
    shas = {p["no"]: p["sha"] for p in result["pages"]}
    shown = part if part["views"] else {**part, "views": assembly_views(result)}
    if not shown["views"]:
        raise ValueError(f"{part['name']} is not drawn anywhere on the sheet: describe it in an answer and let the AI work it out")
    if len(detect_parts(result)) == 1:                                           # the whole drawing is this part: show all of it, not crops
        return whole_pages(result, lambda no: default_cache().get_blob(shas[no]))
    return part_sheet(result, shown, lambda no: default_cache().get_blob(shas[no]))


def _hand_drawing_to_agent(rid: str, part_id: str, job_id: str) -> None:
    """The SolidWorks agent compares the part with the drawing: its picture goes into the job folder (no picture: the agent stays off)."""
    try:
        result = result_with_design(rid)
        png = _part_picture(result, _part(result, part_id))
        folder = WORKFLOW.folder(job_id); folder.mkdir(parents=True, exist_ok=True)
        (folder / "drawing.png").write_bytes(png)
        write_json(folder / "drawing.json", {"general_tolerance": _general_tolerance(result)})   # the notes in SolidWorks judge by it
        from app.agent.playbook import for_result
        notes = for_result(rid, _part(result, part_id).get("name") or part_id)
        if notes:
            (folder / "playbook.txt").write_text(notes, encoding="utf-8")       # the SolidWorks agent reads it with its skill
    except Exception:                                                            # noqa: BLE001 - the build goes on without the agent
        pass


_VIEW_MAP_LOCK = threading.Lock()


def ensure_view_map(rid: str, llm_name=None, client=None) -> None:
    """Once per drawing with several parts: one model call says which part every view shows (section views, unlabelled views) and how many
    of each part the assembly uses (saved as storage/parts/<rid>/views.json, read by detect_parts). A failed call is not fatal."""
    from app.web.parts import detect_parts, numbered_sheet, parse_view_map, view_map_path, VIEWS_PROMPT
    path = view_map_path(rid)
    with _VIEW_MAP_LOCK:                                                        # build lists start in parallel: one call, not three
        if path.is_file():
            return
        result = result_with_design(rid)
        parts = detect_parts(result)
        if len(parts) < 2:
            return
        try:
            from app.llm import make_client
            from app.llm.base import FilePart
            shas = {p["no"]: p["sha"] for p in result["pages"]}
            picture = numbered_sheet(result, lambda no: default_cache().get_blob(shas[no]))
            client = client or make_client(llm_name or result.get("llm") or config.WORKER_LLM_PROVIDER, reasoning_effort="medium")
            names = "\n".join(f"- {p['name']}" for p in parts)
            reply = client.generate_json(VIEWS_PROMPT + "\n\nParts on this sheet:\n" + names, [FilePart(picture, "image/png"), "Which part does each view show?"])
            write_json(path, parse_view_map(reply.data if isinstance(reply.data, dict) else {}, parts))
        except Exception as ex:                                                 # noqa: BLE001 - name matching still works without it
            print(f"view map for {rid} not made: {type(ex).__name__}: {str(ex)[:200]}")


_FITS_LOCK = threading.Lock()


def _fits_path(rid: str) -> Path:
    _batch_path(rid)                                                            # validates the id
    return PART_LISTS / rid / "fits.json"


def load_fits(rid: str) -> list[dict]:
    path = _fits_path(rid)
    return read_json(path).get("fits", []) if path.is_file() else []


def ensure_fits(rid: str, llm_name=None, client=None) -> None:
    """Once per drawing with several parts: one model call reads how the parts fit together (app.assembly.fits): which part holds which, at
    what shared diameter / width. Saved as storage/parts/<rid>/fits.json; used by every part's build list and by the assembly checks. A failed
    call is not fatal (no fits: the parts are built and placed as before)."""
    from app.assembly.fits import PROMPT, parse_fits
    from app.web.parts import detect_parts, numbered_sheet
    path = _fits_path(rid)
    with _FITS_LOCK:
        if path.is_file():
            return
        result = result_with_design(rid)
        parts = detect_parts(result)
        if len(parts) < 2:
            return
        try:
            from app.llm import make_client
            from app.llm.base import FilePart
            shas = {p["no"]: p["sha"] for p in result["pages"]}
            picture = numbered_sheet(result, lambda no: default_cache().get_blob(shas[no]))
            client = client or make_client(llm_name or result.get("llm") or config.WORKER_LLM_PROVIDER, reasoning_effort="medium")
            listing = "\n".join(f"- id {p['id']}: {p['name']} x{p.get('quantity') or 1}" for p in parts)
            reply = client.generate_json(PROMPT + "\n\nParts on this sheet:\n" + listing, [FilePart(picture, "image/png"), "How do these parts fit together?"])
            write_json(path, {"fits": parse_fits(reply.data, [p["id"] for p in parts])})
        except Exception as ex:                                                 # noqa: BLE001 - the parts are still built without it
            print(f"fits for {rid} not read: {type(ex).__name__}: {str(ex)[:200]}")


def _part(result: dict, part_id: str) -> dict:
    from app.web.parts import detect_parts
    part = next((p for p in detect_parts(result) if p["id"] == part_id), None)
    if part is None:
        raise ValueError("That part is not on this drawing")
    return part


def create_part_list(rid: str, part_id: str, llm_name=None, client=None, answers=None, work_it_out=False, repair=True) -> dict:
    """One model call: the part's views (or, with none of its own, the assembly views) + the reviewed measurements + the designer's answers
    -> a build list (full feature menu). work_it_out: the AI may infer unprinted sizes, each marked ASSUMED for the designer to confirm.
    Validated offline; nothing is built."""
    from app.llm import make_client
    from app.llm.base import FilePart
    from app.menu import parse_reply
    from app.web.parts import assembly_views, part_sheet, reader_context, save_part_list
    from app.agent.prompts import reader_system
    if client is None:                                                          # (a test's scripted client answers the list only)
        ensure_view_map(rid, llm_name)                                          # the part's section / unlabelled views come with it
        ensure_fits(rid, llm_name)                                              # how it fits the other parts: its bores, grooves, room
    result = result_with_design(rid)
    if any("human review required" in q or "confirm this" in q for q in result["drawing_model"].get("issues", [])):
        raise ValueError("Approve the measurements on the Review step first: the build list uses the reviewed values")
    part = _part(result, part_id)
    png = _part_picture(result, part)
    work_it_out = work_it_out or not part["views"]                              # nothing printed for it: the AI must work its sizes out
    from app.web.parts import latest_lists
    previous = latest_lists(PART_LISTS, rid).get(part_id)
    context = reader_context(result, part, result["drawing_model"], answers, work_it_out)
    from app.assembly.fits import fits_text
    from app.web.parts import detect_parts
    context += fits_text(load_fits(rid), part_id, {p["id"]: p["name"] for p in detect_parts(result)})
    from app.agent.playbook import for_result
    context += for_result(rid, part.get("name") or part_id)                    # a known drawing: the engineer's reading notes
    effort = config.CAD_REASONING_EFFORT
    if answers and previous and previous["draft"].get("items"):
        # An EDIT, not a new list: the earlier list + the designer's answers. Measured on a connecting rod: a full rewrite at high effort
        # thought for 14,850 tokens (220 s); writing a list from scratch at lower effort returned no 3D steps, so only edits run at medium.
        keep = {k: previous["draft"][k] for k in ("items", "seen_dimensions", "unsupported", "needs_human") if k in previous["draft"]}
        context += ("\nYour previous build list for this part is below. Apply the designer's answers to it: change only the items, numbers and "
                    "questions the answers affect, keep every other item exactly as it is, and return the COMPLETE list in the same format.\n"
                    + json.dumps(keep, ensure_ascii=False))
        effort = "medium"
    attempt = uuid.uuid4().hex[:12]
    provider = llm_name or result.get("llm") or config.WORKER_LLM_PROVIDER
    side_view = None
    if effort != "medium":                                                      # a new list: ask the side-view question at the same time
        from concurrent.futures import ThreadPoolExecutor
        from app.drawing.elevation import ask_elevation
        side_view = ThreadPoolExecutor(1).submit(ask_elevation, client if client is not None else make_client(provider, reasoning_effort="medium"), png)
    with trace.run(attempt, RUNS / attempt, save_files=config.TRACE_FILES, workflow="part_build_list", drawing_result=rid, part=part_id):
        supervisor = Orchestrator(extraction=ExtractionAgent(client if client is not None else make_client(provider, reasoning_effort=effort)))
        try:
            response = supervisor.read_list([FilePart(png, "image/png"), context])
        except LLMError as ex:
            ex.run_id = attempt
            raise
    draft = response.data if isinstance(response.data, dict) else {}
    if effort == "medium" and previous and draft.get("items"):                  # an edit: the format fields it was not shown come from the earlier list
        draft = {**{k: v for k, v in previous["draft"].items() if k not in ("accepted_gaps", "designer_answers")}, **draft}
    try:                                                                        # the elevation pass: a focused second look at the side view
        from app.drawing.elevation import apply_elevation, elevation_from
        from app.geometry import profile_bounds
        from app.menu import parse_reply as _pr
        from app.runner import prepare as _prep
        bl = _pr({**draft, "items": (draft.get("items") or [])[:1]})          # the base alone: a problem in a later item must not skip this pass
        first = _prep(bl)[0].feature if getattr(bl, "items", None) else None
        length = None
        if first is not None and hasattr(first, "profile"):
            x0, x1, _, _ = profile_bounds(first.profile); length = x1 - x0
        found = elevation_from(side_view.result(), draft, length) if (side_view and length) else None
        if found:
            draft = apply_elevation(draft, found)
            # the side shape is now one cut: anything the first list added only to build up height (ring bosses, stacked blocks) would float
            # below it (measured: the triple clamp's end rings hung in the air). One short edit, at medium effort, makes the list consistent.
            note = ("\nThe part's SIDE shape (its heights along its length) is now made by item E1, a side_profile_cut, on a base extruded to the "
                    "FULL height. Remove every item that was there only to build up height or thickness (bosses, rings or blocks added on the front or "
                    "back face that the side outline already contains). Keep E1, the base and every hole, cut and other item exactly. Return the COMPLETE "
                    "list in the same format:\n" + json.dumps({"items": draft["items"]}, ensure_ascii=False))
            editor = client if client is not None else make_client(provider, reasoning_effort="medium")
            fixed = Orchestrator(extraction=ExtractionAgent(editor)).read_list([FilePart(png, "image/png"), context + note]).data
            if isinstance(fixed, dict) and any(i.get("feature") == "side_profile_cut" for i in fixed.get("items") or []):
                draft = {**draft, "items": fixed["items"], **{k: fixed[k] for k in ("unsupported", "needs_human") if k in fixed}}
    except Exception:                                                           # noqa: BLE001 - the pass only adds; a failure keeps the list as it was
        pass
    try:
        parse_reply(draft)
    except ValueError:
        pass                                                                    # kept and reported by the check: the reviewer sees why it is not buildable
    art = save_part_list(PART_LISTS, rid, part, draft, "ai", provider)
    if client is None and repair:
        # the offline check refused the list (an impossible outline, a wrong parameter): the AI gets the exact words and corrects it, at most
        # twice. Seen: a connecting rod's base was a tangent_chain whose circles had no tangent line, and the whole part was not built.
        for _ in range(2):
            wrong = _list_errors(art)
            if not wrong:
                break
            fix = [{"question": "The app's offline check REFUSED your build list. Correct exactly this and keep every other item",
                    "answer": "; ".join(wrong)[:1500] + ". " + REPAIR_HINT}]
            art = create_part_list(rid, part_id, llm_name, answers=(answers or []) + fix, work_it_out=work_it_out, repair=False)
    return art


REPAIR_HINT = ("Change only what the error names. An outline that cannot be made as written (a tangent_chain whose circles have no tangent "
               "line, an arc that does not close) is written another way from the same printed sizes: explicit line and arc segments, or a "
               "polygon with corner radii. A parameter out of range is corrected from the drawing. Never drop the base: the part must still be built.")


def _list_errors(art: dict) -> list[str]:
    """What the check refused, other than the AI's questions / assumptions and the gaps (those are settled at build time)."""
    if not art["draft"].get("items") and art["draft"].get("status") != "stopped":
        return ["the list has no 3D steps"]
    return [b for b in art["check"].get("blocking", []) if not _DOUBTS_ONLY.search(b) and not b.startswith("unsupported items")]


def confirm_part_list(rid: str, part_id: str, answers=None) -> dict:
    from app.web.parts import confirm_part_list as confirm, latest_lists
    art = latest_lists(PART_LISTS, rid).get(part_id)
    if not art:
        raise ValueError("This part has no build list to confirm yet")
    return confirm(PART_LISTS, rid, _part(result_with_design(rid), part_id), art, answers)


def upload_part_list(rid: str, part_id: str, draft) -> dict:
    from app.web.parts import save_part_list
    if not isinstance(draft, dict):
        raise ValueError("A build list file is a JSON object")
    return save_part_list(PART_LISTS, rid, _part(result_with_design(rid), part_id), draft, "file")


def workflow_plan(rid, attempt):
    from app.web.parts import load_part_list
    part_list = load_part_list(PART_LISTS, rid, attempt)
    if part_list is not None:                                                    # a part's build list: the same approval / build / review path
        if part_list["check"]["status"] != "ready":
            raise ValueError("This part's build list is not buildable yet: " + "; ".join(part_list["check"]["blocking"]))
        return part_list, part_list["draft"]
    result = result_with_design(rid)
    if result.get("extraction_strategy") in {"r1", "r2"}:
        raise ValueError("R1/R2 extraction evaluation evidence cannot start or export a CAD workflow")
    assembly = result.get("assembly")
    if assembly and assembly["id"] == attempt:
        # the same rule as a part's build list: only issues that need a human block; "small text is limited by resolution" is optional
        # on the Review page (seen: an engine whose parts all built was then refused for its assembly)
        if any("human review required" in q or "confirm this" in q for q in result["drawing_model"]["issues"]):
            raise ValueError("Resolve the measurement review before starting the assembly")
        if assembly["blockers"]:
            raise ValueError("Resolve assembly questions before building: " + "; ".join(assembly["blockers"]))
        # Bind assembly execution to the separately reviewed measurement layer.
        return {**assembly, "llm": result.get("llm") or config.WORKER_LLM_PROVIDER,
                "measurement_review": result["drawing_model"]}, assembly["plan"]
    artifact = result.get("design")
    if not artifact or artifact["id"] != attempt:
        raise ValueError("The measurement review changed. Reopen the latest plan before building or exporting.")
    return {**artifact, "llm": artifact.get("llm") or result.get("llm") or config.WORKER_LLM_PROVIDER}, downloadable_list(rid, attempt)


WORKFLOW = Workflow(config.PROJECT_ROOT / "storage/workflow", workflow_plan, assets=MODELS)


@lru_cache(maxsize=16)
def _static_payload(path: Path, stamp: tuple[int, int]):
    data = path.read_bytes()
    return data, gzip.compress(data, compresslevel=6, mtime=0), hashlib.sha256(data).hexdigest()


class Handler(BaseHTTPRequestHandler):
    def _static(self, name: str, ctype: str):
        path = HERE / name
        stat = path.stat()
        data, compressed, digest = _static_payload(path, (stat.st_mtime_ns, stat.st_size))
        use_gzip = False
        for encoding in self.headers.get("Accept-Encoding", "").lower().split(","):
            parts = [part.strip() for part in encoding.split(";")]
            if parts[0] == "gzip":
                try:
                    quality = next((float(p[2:]) for p in parts[1:] if p.startswith("q=")), 1)
                    use_gzip = quality > 0
                except ValueError:
                    pass
        tag = f'"{digest}{"-gzip" if use_gzip else ""}"'
        headers = {"ETag": tag, "Vary": "Accept-Encoding", "Cache-Control": "no-cache"}
        if self.headers.get("If-None-Match") == tag:
            self.send_response(304)
            for key, value in headers.items():
                self.send_header(key, value)
            self.end_headers()
            return
        if use_gzip:
            headers["Content-Encoding"] = "gzip"
        return self._send(200, compressed if use_gzip else data, ctype, headers)

    def _send(self, code: int, body: bytes, ctype: str, headers=None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if not headers:
            self.send_header("Cache-Control", "no-store" if ctype.startswith("application/json") or self.path.startswith("/api/workflow/") else "max-age=3600")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _same_origin_json(self):
        """True for a JSON request from this page (no Origin header, or the local server's own origin)."""
        origin, port = self.headers.get("Origin"), self.server.server_port
        return self.headers.get("Content-Type", "").lower().startswith("application/json") and (not origin or origin in {f"http://127.0.0.1:{port}", f"http://localhost:{port}"})

    def _json(self, code: int, data) -> None:
        self._send(code, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            return self._static("index.html", "text/html; charset=utf-8")
        if path == "/assembly.html":
            return self._static("assembly.html", "text/html; charset=utf-8")
        if path == "/panel":                                                    # the chat inside SolidWorks' Task Pane (sw_panel)
            return self._static("panel.html", "text/html; charset=utf-8")
        if path == "/api/panel/jobs":
            from .sw_panel import panel_jobs
            return self._json(200, {"jobs": panel_jobs(WORKFLOW.root)})
        if path == "/api/panel/selection":                                      # what the designer has selected in SolidWorks now
            from .sw_panel import read_selection, say_selection
            sel = read_selection()
            return self._json(200, {"items": sel, "text": say_selection(sel)})
        if path == "/viewer.js":
            return self._static("viewer.js", "text/javascript; charset=utf-8")
        if path == "/solidworks.js":
            return self._static("solidworks.js", "text/javascript; charset=utf-8")
        if path == "/ui.js":
            return self._static("ui.js", "text/javascript; charset=utf-8")
        if path == "/ui.css":
            return self._static("ui.css", "text/css; charset=utf-8")
        if path == "/brand.css":
            return self._static("brand.css", "text/css; charset=utf-8")
        if path == "/gwc-logo.svg":
            return self._static("gwc-logo.svg", "image/svg+xml")
        if re.fullmatch(r"/fonts/poppins-(400|500|600|700)\.woff2", path):
            return self._static(path[1:], "font/woff2")
        if path == "/cam.js":
            return self._static("cam.js", "text/javascript; charset=utf-8")
        if path == "/machining.js":                                             # studio step 4: the 3D machining view
            return self._static("machining.js", "text/javascript; charset=utf-8")
        if path.startswith("/api/cam/"):                                        # machining: programs, library, downloads (app.cam)
            from app.cam import db as cam_db, service as cam
            q = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
            try:
                ver = int(q["version"]) if q.get("version", "").isdigit() else None
                if path == "/api/cam/library":
                    return self._json(200, {"machines": cam_db.machines(), "materials": cam_db.materials(), "tools": cam_db.tools()})
                if path == "/api/cam/job":
                    from app.cam import agents as cam_agents
                    return self._json(200, cam_agents.status(q.get("id", "")))
                if path == "/api/cam/program":
                    return self._json(200, cam.open_program(q.get("result_id", ""), q.get("part_id", ""), ver))
                if path == "/api/cam/fusion" and ver:                           # the Fusion CAM job: job.json + script (+ the part's STEP)
                    from app.cam import fusion as cam_fusion
                    prog = cam_db.program(q.get("result_id", ""), q.get("part_id", ""), ver)
                    if not prog:
                        raise ValueError("No such program version")
                    step, meta = _step_and_meta(prog["job_id"])                 # no STEP yet: the zip says where to put it
                    name, data = cam_fusion.package(prog, step, meta)
                    return self._send(200, data, "application/zip", {"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})
                if path == "/api/cam/fusion_status":
                    from app.cam import fusion as cam_fusion
                    return self._json(200, cam_fusion.status(q.get("name", "")))
                if path == "/api/cam/download" and ver:
                    name, data = cam.download(q.get("result_id", ""), q.get("part_id", ""), ver)
                    return self._send(200, data, "text/plain; charset=utf-8", {"Content-Disposition": f'attachment; filename="{name}"',
                                                                                "Cache-Control": "no-store"})
            except ValueError as ex:
                return self._json(409, {"error": str(ex)})
            return self._json(404, {"error": "not found"})
        if path == "/api/config":
            return self._json(200, {"providers": providers(), "default": config.WORKER_LLM_PROVIDER, "max_files": MAX_FILES,
                                    "models": {"domo": config.DOMO_MODEL, "gemini": config.GEMINI_MODEL}})
        m = re.fullmatch(r"/api/parts/([0-9a-f]{12})", path)
        if m:
            try:
                return self._json(200, parts_overview(m.group(1)))
            except (OSError, ValueError) as ex:
                return self._json(404, {"error": str(ex)})
        if path == "/api/results":
            return self._json(200, {"results": recent_results()})
        if path == "/api/harness":
            from app.agent.harness import capabilities
            return self._json(200, capabilities())
        m = re.fullmatch(r"/api/chat/([0-9a-f]{12})", path)
        if m:
            try:
                return self._json(200, chat_history(m.group(1)))
            except (ValueError, OSError) as ex:
                return self._json(409, {"error": str(ex)})
        m = re.fullmatch(r"/api/workflow/result/([0-9a-f]{12})", path)
        if m:
            try:
                return self._json(200, WORKFLOW.latest(m.group(1)))
            except (ValueError, OSError) as ex:
                return self._json(409, {"error": str(ex)})
        m = re.fullmatch(r"/api/workflow/([0-9a-f]{12})/dimensions", path)
        if m:                                                                   # drawing vs model, per step, placed on the review mesh
            try:
                q = parse_qs(urlparse(self.path).query).get("accuracy", [""])[0]
                accuracy = float(q) if q else None
                if accuracy is not None and not 0.0005 <= accuracy <= 5:
                    raise ValueError("accuracy must be between 0.0005 and 5 mm")
                return self._json(200, job_dimensions(m.group(1), accuracy))
            except (ValueError, OSError, KeyError) as ex:
                return self._json(409, {"error": str(ex)})
        m = re.fullmatch(r"/api/workflow/([0-9a-f]{12})/(progress|live/([a-z0-9_]{1,40})\.png)", path)
        if m:                                                                   # a build's live progress and its pictures
            folder = WORKFLOW.folder(m.group(1))
            if m.group(2) == "progress":
                f = folder / "progress.json"
                from app.assembly.jobs import read_json
                return self._json(200, read_json(f) if f.is_file() else {"steps": [], "log": [], "phase": "waiting"})
            f = folder / "drawing.png" if m.group(3) == "drawing" else folder / "live" / f"{m.group(3)}.png"
            return self._send(200, f.read_bytes(), "image/png") if f.is_file() else self._json(404, {"error": "no picture yet"})
        m = re.fullmatch(r"/api/workflow/([0-9a-f]{12})(?:/(preview|mesh|download/(SLDPRT|SLDASM|STEP|STL|BUNDLE)))?", path)
        if m:
            try:
                jid, kind, fmt = m.groups()
                if kind is None:
                    return self._json(200, WORKFLOW.status(jid))
                artifact = WORKFLOW.artifact(jid, fmt or kind)
                if kind == "mesh":
                    from app.preview import read_stl
                    import numpy as np
                    mesh = read_stl(artifact)
                    if len(mesh) > 250000 or not np.isfinite(mesh).all():
                        raise ValueError("Mesh is too large or invalid for interactive review; use the saved preview and SolidWorks")
                    return self._json(200, {"triangles": mesh.reshape(-1).round(5).tolist(), "unit": "mm"})
                return self._send(200, artifact.read_bytes(), "image/png" if kind == "preview" else "application/octet-stream")
            except (ValueError, OSError, KeyError) as ex:
                return self._json(409, {"error": str(ex)})
        m = re.fullmatch(r"/api/assembly/([0-9a-f]{12})/([0-9a-f]{12})(/plan)?", path)
        if m:
            try:
                artifact = assembly_artifact(m.group(1), m.group(2))
                return self._json(200, artifact["plan"] if m.group(3) else artifact)
            except (ValueError, OSError) as ex:
                return self._json(409, {"error": str(ex)})
        if path.startswith("/api/page/"):
            sha = path.rsplit("/", 1)[-1]
            data = default_cache().get_blob(sha) if _HEX.match(sha) else None
            if data is None and _HEX.fullmatch(sha):
                retained = EVIDENCE / "blobs" / sha
                if retained.is_file():
                    candidate = retained.read_bytes()
                    if hashlib.sha256(candidate).hexdigest() == sha:
                        data = candidate
            return self._send(200, data, "image/png") if data else self._json(404, {"error": "no such page"})
        if path.startswith("/api/result/"):
            rid = path.rsplit("/", 1)[-1]
            f = RESULTS / f"{rid}.json"
            if not _ID.fullmatch(rid) or not f.is_file():
                return self._json(404, {"error": "no such result"})
            try:
                return self._json(200, result_with_design(rid))
            except (ValueError, OSError, KeyError) as ex:
                return self._json(409, {"error":f"Saved evidence needs attention: {ex}"})
        m = re.fullmatch(r"/api/design/([0-9a-f]{12})(?:/([0-9a-f]{12}))?/list", path)
        if m:
            try:
                return self._json(200, downloadable_list(m.group(1), m.group(2)))
            except (ValueError, OSError) as ex:
                return self._json(409, {"error": str(ex)})
        if path.startswith("/api/trace/"):                                    # the run's events (also for a run that failed)
            rid = path.rsplit("/", 1)[-1]
            f = RUNS / rid / "trace.jsonl"
            if not (_ID.match(rid) and f.is_file()):
                return self._json(404, {"error": "no trace for this run"})
            return self._json(200, [json.loads(line) for line in f.read_text(encoding="utf-8").splitlines() if line.strip()])
        m = re.match(r"^/api/run/([0-9a-f]{12})/(file/([^/]+)|log)$", path)  # a file the model was shown / answered, or run.log
        if m:
            rid, name = m.group(1), m.group(3)
            f = RUNS / rid / ("run.log" if name is None else f"files/{name}")
            if name is not None and not _FILE.match(name) or not f.is_file():
                return self._json(404, {"error": "no such file"})
            ctype = {"png": "image/png", "jpeg": "image/jpeg", "webp": "image/webp", "json": "text/plain; charset=utf-8",
                     "pdf": "application/pdf"}.get(f.suffix.lstrip("."), "text/plain; charset=utf-8")
            return self._send(200, f.read_bytes(), ctype)
        self._json(404, {"error": "not found"})

    def do_POST(self):
        if self.path not in ("/api/read", "/api/reread", "/api/chat", "/api/review", "/api/plan", "/api/assess", "/api/clarify", "/api/parts/create", "/api/parts/upload", "/api/parts/confirm", "/api/parts/ai-resolve", "/api/parts/assemble", "/api/parts/assemble-approve", "/api/parts/build-in-solidworks", "/api/parts/build-all", "/api/parts/approve-all", "/api/assembly/read", "/api/assembly/review", "/api/assembly/model", "/api/workflow/start", "/api/workflow/decision", "/api/cam"):
            return self._json(404, {"error": "not found"})
        size = int(self.headers.get("Content-Length") or 0)
        if not 0 < size <= MAX_BODY:
            return self._json(413, {"error": f"the upload must be under {MAX_BODY // 1024 // 1024} MB"})
        rid = uuid.uuid4().hex[:12]
        try:
            body = json.loads(self.rfile.read(size))
            if not isinstance(body, dict):
                raise ValueError("send a JSON object")
            llm = body.get("llm") if body.get("llm") in ("domo", "gemini") else None
            if self.path == "/api/chat":
                if not self._same_origin_json():
                    return self._json(403, {"error": "Send replies from this drawing workspace"})
                if not _PLAN_LOCK.acquire(blocking=False):
                    return self._json(409, {"error": "A review or plan is running. Wait for it to finish before replying."})
                try:
                    if body.get("mode")=="ask":
                        return self._json(200,chat_question(str(body.get("result_id","")),str(body.get("source_hash","")),str(body.get("model_hash","")),body.get("text"),str(body.get("target","note"))))
                    if body.get("mode","correct")!="correct": raise ValueError("Choose ask or correct chat mode")
                    return self._json(200, chat_reply(str(body.get("result_id", "")), str(body.get("source_hash", "")), str(body.get("model_hash", "")),
                                                     str(body.get("target", "note")), body.get("text"), measurement=body.get("measurement"), view=body.get("view")))
                finally:
                    _PLAN_LOCK.release()
            if self.path == "/api/cam":                                         # machining: the person's actions (generate, edit, approve, machines)
                if not self._same_origin_json():
                    return self._json(403, {"error": "Use the Machining panel of this app"})
                return self._json(200, cam_action(body, llm))
            if self.path == "/api/reread":
                return self._json(200, reread_result(str(body.get("result_id", "")), rid, llm))
            if self.path.startswith("/api/workflow/"):
                # Native actions must be explicit same-origin JSON requests.
                if not self._same_origin_json():
                    return self._json(403, {"error": "Use this app's confirmation controls to continue the workflow"})
                if self.path.endswith("/start"):
                    job = WORKFLOW.create(str(body.get("result_id", "")), str(body.get("attempt", "")))
                    if body.get("build") is True:
                        gaps = [str(g) for g in body.get("accepted_gaps") or [] if isinstance(g, str)]
                        job = WORKFLOW.action(job["id"], job["revision"], "build", accepted_gaps=gaps)
                    return self._json(200, job)
                decision = {key: body[key] for key in ("review_hash", "compared_drawing", "checked_measurements", "message", "params", "accepted_gaps") if key in body}
                if body.get("action") == "correct" and body.get("use_selection") is True and str(decision.get("message", "")).strip():
                    from .sw_panel import read_selection, say_selection        # read NOW, as the designer presses Send (the panel's view may be old)
                    picked = say_selection(read_selection())
                    if picked:
                        decision["message"] = f"{decision['message'].strip()}\n[Selected in SolidWorks, model coordinates: {picked}]"
                return self._json(200, WORKFLOW.action(str(body.get("job_id", "")), body.get("revision"), str(body.get("action", "")), **decision))
            if self.path == "/api/parts/build-in-solidworks":
                if not self._same_origin_json():
                    return self._json(403, {"error": "Start builds from this drawing workspace"})
                return self._json(200, build_in_solidworks(str(body.get("result_id", "")), llm, again=body.get("again") is True))
            if self.path in ("/api/parts/assemble", "/api/parts/assemble-approve"):
                if not self._same_origin_json():
                    return self._json(403, {"error": "Start this from the drawing workspace"})
                rid = str(body.get("result_id", ""))
                if self.path.endswith("/assemble"):
                    if not _PLAN_LOCK.acquire(blocking=False):
                        return self._json(409, {"error": "A plan is already running. Wait for it to finish."})
                    try:
                        return self._json(200, assemble_parts(rid, llm))
                    finally:
                        _PLAN_LOCK.release()
                return self._json(200, approve_assembly(rid, str(body.get("attempt", ""))))
            if self.path == "/api/parts/ai-resolve":
                if not self._same_origin_json():
                    return self._json(403, {"error": "Start this from the drawing workspace"})
                ids = body.get("part_ids") if isinstance(body.get("part_ids"), list) else []
                return self._json(200, resolve_with_ai(str(body.get("result_id", "")), [str(i) for i in ids], llm))
            if self.path in ("/api/parts/build-all", "/api/parts/approve-all"):
                if not self._same_origin_json():
                    return self._json(403, {"error": "Start builds from this drawing workspace"})
                rid = str(body.get("result_id", ""))
                if self.path.endswith("/build-all"):
                    return self._json(200, start_batch(rid, llm))
                accepted = body.get("accepted_gaps") if isinstance(body.get("accepted_gaps"), dict) else {}
                return self._json(200, approve_batch(rid, str(body.get("batch_id", "")), accepted))
            if self.path in ("/api/parts/create", "/api/parts/upload", "/api/parts/confirm"):
                if not self._same_origin_json():
                    return self._json(403, {"error": "Create build lists from this drawing workspace"})
                if not _PLAN_LOCK.acquire(blocking=False):
                    return self._json(409, {"error": "A review or plan is running. Wait for it to finish."})
                try:
                    rid, pid = str(body.get("result_id", "")), str(body.get("part_id", ""))
                    answers = body.get("answers") if isinstance(body.get("answers"), list) else None
                    if self.path.endswith("/create"):
                        return self._json(200, create_part_list(rid, pid, llm, answers=answers, work_it_out=body.get("work_it_out") is True))
                    if self.path.endswith("/confirm"):
                        return self._json(200, confirm_part_list(rid, pid, answers))
                    return self._json(200, upload_part_list(rid, pid, body.get("list")))
                finally:
                    _PLAN_LOCK.release()
            if self.path == "/api/clarify":
                if not self._same_origin_json():
                    return self._json(403, {"error": "Ask for suggestions from this drawing workspace"})
                if not _PLAN_LOCK.acquire(blocking=False):
                    return self._json(409, {"error": "A review or plan is running. Wait for it to finish."})
                try:
                    return self._json(200, clarify_suggestions(str(body.get("result_id", "")), llm))
                finally:
                    _PLAN_LOCK.release()
            if self.path == "/api/assess":
                if not _PLAN_LOCK.acquire(blocking=False):
                    return self._json(409, {"error": "A plan or assessment is already running. Wait for it to finish."})
                try:
                    return self._json(200, assess_result(str(body.get("result_id", "")), llm))
                finally:
                    _PLAN_LOCK.release()
            if self.path == "/api/review":
                if not _PLAN_LOCK.acquire(blocking=False):
                    return self._json(409, {"error": "A review is already being saved. Wait for it to finish."})
                try:
                    reviewed = review_result(str(body.get("result_id", "")), str(body.get("source_hash", "")), Resolutions.model_validate(body.get("resolutions") or {}))
                    start_lists_early(str(body.get("result_id", "")))             # measurements approved: write the build lists now, not at the button
                    return self._json(200, reviewed)
                finally:
                    _PLAN_LOCK.release()
            if self.path == "/api/assembly/model":
                return self._json(200, import_model(str(body.get("name", "")), base64.b64decode(body.get("data", ""), validate=True), MODELS))
            if self.path in ("/api/assembly/read", "/api/assembly/review"):
                if not _PLAN_LOCK.acquire(blocking=False):
                    return self._json(409, {"error": "A plan is already running. Wait for it to finish."})
                try:
                    if self.path.endswith("/read"):
                        artifact = assembly_read_result(str(body.get("result_id", "")), llm)
                    else:
                        artifact = assembly_review_result(str(body.get("result_id", "")), str(body.get("attempt", "")), body.get("plan"), body.get("review_notes"))
                    return self._json(200, artifact)
                finally:
                    _PLAN_LOCK.release()
            if self.path == "/api/plan":
                if not _PLAN_LOCK.acquire(blocking=False):
                    return self._json(409, {"error": "A plan is already running. Wait for it to finish."})
                try:
                    artifact = plan_result(str(body.get("result_id", "")), str(body.get("source_hash", "")),
                                           Resolutions.model_validate(body.get("resolutions") or {}), llm)
                    return self._json(200, artifact)
                finally:
                    _PLAN_LOCK.release()
            if body.get("stream") is True:
                return self._read_stream(rid, body, llm)
            return self._json(200, run(rid, body.get("files") or [], llm, bool(body.get("read")), workflow=body.get("workflow") is True, progressive=body.get("progressive") is True, strategy=body.get("strategy", "legacy")))
        except (ValueError, json.JSONDecodeError) as ex:                      # bad upload: the user can fix it
            return self._json(400, {"error": str(ex), "id": rid if (RUNS / rid).is_dir() else None})
        except Exception as ex:                                               # model or file failure: show it, keep serving; the trace says why
            error_id = getattr(ex, "run_id", rid)
            return self._json(502, {"error": f"{type(ex).__name__}: {str(ex)[:300]}", "id": error_id if (RUNS / error_id).is_dir() else None})

    def _read_stream(self, rid, body, llm):
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        lock = threading.Lock()
        def emit(event):
            data = (json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8")
            with lock:
                self.wfile.write(data)
                self.wfile.flush()
        try:
            result = run(rid, body.get("files") or [], llm, bool(body.get("read")), workflow=body.get("workflow") is True,
                         progressive=body.get("progressive") is True, on_progress=emit, strategy=body.get("strategy", "legacy"))
            emit({"event":"result", "result":result})
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception as ex:
            try:
                emit({"event":"error", "id":rid, "error":f"{type(ex).__name__}: {str(ex)[:300]}"})
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

    def log_message(self, fmt, *args):                                        # one short line per request
        print(f"{self.address_string()} {fmt % args}")


def main(port: int = 8765) -> None:
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    if os.name == "nt":
        def warm_ocr():
            from app.perception.ocr import prewarm_ocr
            try:
                prewarm_ocr()
                from app.perception import hybrid  # initialize the evidence schema before an upload
                from app.llm import make_client
                if config.WORKER_LLM_PROVIDER=="domo" and providers()["domo"]:
                    make_client("domo",reasoning_effort=config.EXTRACTION_REASONING_EFFORT)
            except Exception as error: print(f"OCR initialization deferred: {type(error).__name__}")
        threading.Thread(target=warm_ocr,daemon=True,name="ocr-startup").start()
        if os.getenv("SW_PANEL", "on").strip().lower() not in ("off", "0", "false", "no"):
            from .sw_panel import keep_panel
            keep_panel(port)                                                    # the chat tab in SolidWorks' Task Pane
    print(f"open http://127.0.0.1:{port}   (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    import sys
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 8765)
