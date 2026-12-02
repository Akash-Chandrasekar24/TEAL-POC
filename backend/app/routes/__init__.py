"""HTTP routes, one module per area. A handler registers itself with @get(pattern) or @post(pattern, origin=..., lock=...);
app.server's Handler only finds the route and calls it. Patterns are matched whole (re.fullmatch), in registration order.

GET handler:  fn(req, *groups)                 req is the request handler (req._json, req._send, req._static, req.query)
POST handler: fn(req, body, llm, rid, *groups) body is the JSON object, llm the chosen model or None, rid a fresh run id
POST options: origin="message"  refuse with 403 + message unless the request is a same-origin JSON request
              lock="message"    refuse with 409 + message while another review / plan holds the plan lock
"""
from __future__ import annotations

import re

ROUTES: dict[str, list] = {"GET": [], "POST": []}


def _add(method: str, pattern: str, **opts):
    def register(fn):
        ROUTES[method].append((re.compile(pattern), fn, opts))
        return fn
    return register


def get(pattern: str):
    return _add("GET", pattern)


def post(pattern: str, *, origin: str | None = None, lock: str | None = None):
    return _add("POST", pattern, origin=origin, lock=lock)


def find(method: str, path: str):
    """(handler, groups, options) of the first route matching the whole path, else None."""
    for rx, fn, opts in ROUTES[method]:
        m = rx.fullmatch(path)
        if m:
            return fn, m.groups(), opts
    return None


def load() -> None:
    """Register every route module (static first: it serves the pages)."""
    from app.routes import static, panel, cam, drawing, parts, assembly, workflow  # noqa: F401
