"""The chat panel inside SolidWorks' Task Pane: its jobs and the designer's current selection."""
from __future__ import annotations

from app.web import server

from . import get


@get(r"/api/panel/jobs")
def panel_jobs(req):
    from app.web.sw_panel import panel_jobs
    return req._json(200, {"jobs": panel_jobs(server.WORKFLOW.root)})


@get(r"/api/panel/selection")
def panel_selection(req):                                                   # what the designer has selected in SolidWorks now
    from app.web.sw_panel import read_selection, say_selection
    sel = read_selection()
    return req._json(200, {"items": sel, "text": say_selection(sel)})
