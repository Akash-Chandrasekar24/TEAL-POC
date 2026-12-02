"""The FUSION CAM AGENT: on top of the rule-based plan made inside Fusion. When a Plan in Fusion job comes back with problems (a step
Fusion refused, an operation without a valid toolpath, Fusion's warnings, a hole no tool fitted), the agent works on the job's open
Fusion document through the Fusion CAM MCP server (app.integrations.fusion.mcp_server): it looks, changes tools / parameters /
operations, regenerates, and finishes with done or give_up. When it changed something, the job is generated and posted again and that
G-code comes back to the app (checked and approved there like any other).

Guards (in code, not left to the model): every call is forced onto this job; only the tools in ALLOWED; parameters only from PARAMS;
spindle speed and feeds inside the machine's limits; a turn budget. The model only returns JSON (one tool call per reply).
"""
from __future__ import annotations

import asyncio
import json
import os
import re
from contextlib import AsyncExitStack
from dataclasses import dataclass, field

from app.agents.prompts import load as load_prompt

FIX = load_prompt("fusion_fix")
ALLOWED = {"list_setups", "get_operation_info", "read_part_features", "set_operation_parameter", "get_tool_libraries", "search_tools",
           "assign_tool", "create_cam_operation", "delete_operation", "generate_toolpath", "check_toolpath", "configure_stock",
           "get_materials", "set_stock_material"}
CHANGES = {"set_operation_parameter", "assign_tool", "create_cam_operation", "delete_operation", "configure_stock", "set_stock_material"}
PARAMS = {"tool_spindleSpeed", "tool_feedCutting", "tool_feedPlunge", "tool_coolant", "maximumStepdown", "optimalLoad", "stepover",
          "cycleType", "incrementalDepth", "stockToLeave", "finishingStockToLeave"}
STOP = {"done", "give_up"}
_NUM = re.compile(r"-?\d+(?:\.\d+)?")


def guard(tool: str, args: dict, machine: dict) -> str | None:
    """Why this call is refused (None = allowed)."""
    if tool not in ALLOWED:
        return f"tool {tool!r} is not available to you here: use one of {sorted(ALLOWED)} or done / give_up"
    if tool == "set_operation_parameter":
        name, value = str(args.get("name", "")), str(args.get("value", ""))
        if name not in PARAMS:
            return f"parameter {name!r} may not be changed here: one of {sorted(PARAMS)}"
        m = _NUM.search(value)
        v = float(m.group()) if m else None
        if name == "tool_spindleSpeed" and v is not None and not machine.get("min_rpm", 0) <= v <= machine.get("max_rpm", 1e9):
            return f"spindle speed {v:g} rpm is outside the machine's {machine.get('min_rpm')}-{machine.get('max_rpm')} rpm"
        if name in ("tool_feedCutting", "tool_feedPlunge") and v is not None and v > machine.get("max_feed", 1e9):
            return f"feed {v:g} mm/min is above the machine's maximum {machine.get('max_feed')} mm/min"
    return None


@dataclass
class Outcome:
    status: str = "unchanged"                    # fixed | unchanged | gave_up | failed
    summary: str = ""
    actions: list = field(default_factory=list)
    nc: str | None = None


class FusionCamAgent:
    """`llm`: a JSON model client (generate_json). `session`: list_tools() / call(tool, args) -> dict (the MCP client, or a fake)."""

    def __init__(self, llm, session, job: str, machine: dict, *, turns: int = 8):
        self.llm, self.session, self.job, self.machine, self.turns = llm, session, job, machine, turns

    async def fix(self, problems: list, post_name: str, turning: bool = False) -> Outcome:
        out = Outcome()
        tools = [t for t in await self.session.list_tools() if t["name"] in ALLOWED]
        history, changed = [], False
        for _ in range(self.turns):
            context = {"job": self.job, "machine": {k: self.machine.get(k) for k in ("name", "min_rpm", "max_rpm", "max_feed", "travel")},
                       "problems": problems, "tools": tools, "your_calls_so_far": history[-12:]}
            try:
                reply = await asyncio.to_thread(self.llm.generate_json, FIX, [json.dumps(context, ensure_ascii=False, default=str)])
                act = reply.data if isinstance(reply.data, dict) else {}
            except Exception as ex:                                             # the model is not reachable: a person takes over
                out.status, out.summary = "failed", f"the model call failed: {ex}"[:300]
                break
            tool = str(act.get("tool") or "")
            args = act.get("args") if isinstance(act.get("args"), dict) else {}
            if tool in STOP:
                out.summary = str(args.get("summary") or args.get("reason") or "")[:1000]
                out.status = "gave_up" if tool == "give_up" and not changed else ("fixed" if changed else "unchanged")
                out.actions.append({"tool": tool, "why": act.get("why"), "result": out.summary})
                break
            refused = guard(tool, args, self.machine)
            if refused:
                result = {"refused": refused}
            else:
                if "job" in {p for t in tools if t["name"] == tool for p in (t.get("parameters") or {})}:
                    args["job"] = self.job                                      # always this job's document
                try:
                    result = await self.session.call(tool, args)
                    changed |= tool in CHANGES
                except Exception as ex:
                    result = {"error": str(ex)[:500]}
            out.actions.append({"tool": tool, "args": args, "why": act.get("why"), "result": _short(result)})
            history.append({"tool": tool, "args": args, "result": _short(result)})
        else:
            out.summary = f"no answer within {self.turns} tool calls"
            out.status = "fixed" if changed else "unchanged"
        if changed and out.status != "failed":
            try:
                await self.session.call("generate_toolpath", {"job": self.job})
                out.nc = (await self.session.call("post_process", {"job": self.job, "filename": post_name, "turning": turning})).get("nc")
                out.status = "fixed"
            except Exception as ex:
                out.status, out.summary = "failed", (out.summary + f" | posting again failed: {ex}")[:1000]
        return out


def _short(result, limit: int = 1500):
    text = json.dumps(result, ensure_ascii=False, default=str)
    return result if len(text) <= limit else {"truncated": text[:limit]}


class McpSession:
    """The Fusion CAM MCP server over stdio (the same SDK the SolidWorks client uses)."""

    async def __aenter__(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
        from app.core import config
        self._stack = AsyncExitStack()
        params = StdioServerParameters(command=str(config.PYTHON_EXE), args=["-B", "-m", "app.integrations.fusion.mcp_server"],
                                       cwd=str(config.BACKEND_DIR), env={**os.environ})
        read, write = await self._stack.enter_async_context(stdio_client(params))
        self._s = await self._stack.enter_async_context(ClientSession(read, write))
        await asyncio.wait_for(self._s.initialize(), timeout=60)
        return self

    async def __aexit__(self, *exc):
        await self._stack.aclose()

    async def list_tools(self) -> list[dict]:
        tools = (await self._s.list_tools()).tools
        return [{"name": t.name, "description": t.description, "parameters": (t.input_schema or {}).get("properties", {})} for t in tools]

    async def call(self, tool: str, args: dict) -> dict:
        r = await self._s.call_tool(tool, args, read_timeout_seconds=900)
        text = "".join(getattr(c, "text", "") for c in (r.content or []))
        if r.is_error:
            raise RuntimeError(text or "the tool failed")
        if isinstance(r.structured_content, dict):
            return r.structured_content.get("result", r.structured_content) if set(r.structured_content) == {"result"} else r.structured_content
        try:
            return json.loads(text)
        except ValueError:
            return {"text": text}


def run_fix(job: str, problems: list, machine: dict, post_name: str, turning: bool = False) -> Outcome:
    """The agent on one job, with the worker model and the real MCP server (FUSION_AGENT=off switches it off)."""
    if os.getenv("FUSION_AGENT", "on").strip().lower() in ("off", "0", "false", "no"):
        return Outcome(status="unchanged", summary="the Fusion agent is switched off (FUSION_AGENT=off)")
    from app.core import config
    from app.llm import make_client

    async def go():
        async with McpSession() as s:
            agent = FusionCamAgent(make_client(config.WORKER_LLM_PROVIDER, reasoning_effort="medium"), s, job, machine,
                                   turns=int(os.getenv("FUSION_AGENT_TURNS", "8")))
            return await agent.fix(problems, post_name, turning)
    try:
        return asyncio.run(go())
    except Exception as ex:
        return Outcome(status="failed", summary=f"the Fusion agent could not run: {ex}"[:500])
