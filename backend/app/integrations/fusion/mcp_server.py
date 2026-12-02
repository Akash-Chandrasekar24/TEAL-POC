"""The Fusion CAM MCP server: Autodesk Fusion's CAM tools for an agent. Built with MCPServer (FastMCP, renamed in mcp 2.x).

    ..\\.venv\\Scripts\\python -m app.integrations.fusion.mcp_server          (stdio; run from backend\\)

Every tool is forwarded through the bridge (fusion_bridge.py) to the TealCam add-in, which runs it on Fusion's main thread
(fusion_tools.py). Fusion must be open with the add-in running. The tools work on the document of a Plan in Fusion job (`job` = its
inbox folder name, from list_jobs). There is no simulation tool: Fusion's API cannot run the machining simulation; check_toolpath and
each operation's messages are what it offers. The app's own agent (app.agents.fusion_agent) uses this server; Claude Code can too:
    claude mcp add fusion-cam -- <python> -m app.integrations.fusion.mcp_server
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer

from app.integrations.fusion import fusion_bridge

INBOX = Path(os.getenv("FUSION_INBOX") or Path.home() / "FusionInbox")
server = MCPServer("fusion-cam", instructions="CAM in Autodesk Fusion: inspect a job's setups and operations, change tools, parameters, "
                                             "stock, machine; generate, check and post toolpaths. Lengths are in mm.")


def _call(tool: str, **args: Any) -> dict:
    return fusion_bridge.call(tool, {k: v for k, v in args.items() if v is not None}, INBOX)


@server.tool()
def list_jobs() -> dict:
    """The Fusion documents of Plan in Fusion jobs that are open now (their names are the `job` argument of the other tools)."""
    return _call("list_jobs")


@server.tool()
def read_part_features(job: str) -> dict:
    """The part as Fusion sees it: size (mm), holes (diameter, side it opens to, depth, through, threaded, counterbored), the smallest
    inside corner radius, and whether it is turned (round about one axis)."""
    return _call("read_part_features", job=job)


@server.tool()
def list_setups(job: str) -> dict:
    """Every setup with its operations: whether each has a valid toolpath, and Fusion's warning or error on it."""
    return _call("list_setups", job=job)


@server.tool()
def get_operation_info(job: str, setup: str, operation: str) -> dict:
    """One operation: its tool (type, diameter, flute and overall length, number), main parameters (spindle speed, feeds, stepdown,
    cycle...), toolpath state and Fusion's messages."""
    return _call("get_operation_info", job=job, setup=setup, operation=operation)


@server.tool()
def set_operation_parameter(job: str, setup: str, operation: str, name: str, value: str, quoted: bool = False) -> dict:
    """Set one operation parameter by its internal name (e.g. tool_spindleSpeed '6000 rpm', tool_feedCutting '800 mm/min',
    maximumStepdown '2 mm'; quoted=True for a choice such as tool_coolant 'flood'). Generate the toolpath again afterwards."""
    return _call("set_operation_parameter", job=job, setup=setup, operation=operation, name=name, value=value, quoted=quoted)


@server.tool()
def get_tool_libraries() -> dict:
    """The tool libraries Fusion offers (URLs): Autodesk's sample milling and hole-making libraries, and local / cloud ones."""
    return _call("get_tool_libraries")


@server.tool()
def search_tools(type: str | None = None, diameter_min: float = 0.0, diameter_max: float = 1000.0, library: str | None = None,
                 limit: int = 30) -> dict:
    """Tools by type (first word: 'flat', 'ball', 'bull', 'face', 'drill', 'spot', 'tap', 'turning') and diameter range in mm, each with
    its `library` and `index` (what assign_tool and create_cam_operation take)."""
    return _call("search_tools", type=type, diameter_min=diameter_min, diameter_max=diameter_max, library=library, limit=limit)


@server.tool()
def assign_tool(job: str, setup: str, operation: str, library: str, index: int) -> dict:
    """Give an operation another tool (library + index from search_tools). Generate the toolpath again afterwards."""
    return _call("assign_tool", job=job, setup=setup, operation=operation, library=library, index=index)


@server.tool()
def get_available_machines() -> dict:
    """Machines in Fusion's machine library: url, vendor, model, description."""
    return _call("get_available_machines")


@server.tool()
def get_machine_details(url: str) -> dict:
    """One machine from get_available_machines: vendor, model, description, whether it has a post and a simulation model."""
    return _call("get_machine_details", url=url)


@server.tool()
def assign_machine(job: str, setup: str, url: str) -> dict:
    """Use this machine (url from get_available_machines) for a setup."""
    return _call("assign_machine", job=job, setup=setup, url=url)


@server.tool()
def get_materials(job: str) -> dict:
    """The stock materials of the job's document."""
    return _call("get_materials", job=job)


@server.tool()
def set_stock_material(job: str, setup: str, name: str) -> dict:
    """Set a setup's stock material (a name from get_materials)."""
    return _call("set_stock_material", job=job, setup=setup, name=name)


@server.tool()
def configure_stock(job: str, setup: str, side_mm: float | None = None, top_mm: float | None = None, bottom_mm: float | None = None) -> dict:
    """A setup's stock as offsets around the part (relative box), in mm; a value left out stays as it is."""
    return _call("configure_stock", job=job, setup=setup, side_mm=side_mm, top_mm=top_mm, bottom_mm=bottom_mm)


@server.tool()
def create_cam_setup(job: str, name: str, up: str = "+z", process: str = "milling") -> dict:
    """A new setup: 'milling' or 'turning', its WCS Z pointing `up` (+z, -z, +x, -x, +y, -y)."""
    return _call("create_cam_setup", job=job, name=name, up=up, process=process)


@server.tool()
def create_cam_operation(job: str, setup: str, strategy: str, library: str, index: int, name: str,
                         parameters: dict[str, str] | None = None) -> dict:
    """A new operation: strategy ('face', 'adaptive', 'adaptive2d', 'contour2d', 'parallel', 'drill', 'turningFace', ...), a tool
    (library + index from search_tools), its name and parameters {internal name: expression}. Generate its toolpath afterwards."""
    return _call("create_cam_operation", job=job, setup=setup, strategy=strategy, library=library, index=index, name=name, parameters=parameters)


@server.tool()
def delete_operation(job: str, setup: str, operation: str) -> dict:
    """Remove an operation."""
    return _call("delete_operation", job=job, setup=setup, operation=operation)


@server.tool()
def generate_toolpath(job: str, setup: str | None = None, operation: str | None = None) -> dict:
    """Generate the toolpaths of one operation, one setup, or the whole job; returns each operation's state and Fusion's messages."""
    return _call("generate_toolpath", job=job, setup=setup, operation=operation)


@server.tool()
def check_toolpath(job: str, setup: str, operation: str) -> dict:
    """Fusion's own check of one operation's toolpath, with its messages (the API has no machining simulation)."""
    return _call("check_toolpath", job=job, setup=setup, operation=operation)


@server.tool()
def post_process(job: str, filename: str, turning: bool = False) -> dict:
    """Post every operation of the job to G-code in the job's inbox folder with Autodesk's generic post; returns the NC file's path."""
    return _call("post_process", job=job, folder=str(INBOX / job), filename=filename, turning=turning)


if __name__ == "__main__":
    server.run("stdio")
