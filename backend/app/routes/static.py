"""The web UI's files (frontend/): pages, scripts, styles, logo and fonts."""
from __future__ import annotations

from app.routes import get

JS, CSS, HTML = "text/javascript; charset=utf-8", "text/css; charset=utf-8", "text/html; charset=utf-8"
FILES = {"/": ("index.html", HTML), "/index.html": ("index.html", HTML), "/assembly.html": ("assembly.html", HTML),
         "/panel": ("panel.html", HTML),                                    # the chat inside SolidWorks' Task Pane (sw_panel)
         "/viewer.js": ("viewer.js", JS), "/solidworks.js": ("solidworks.js", JS), "/ui.js": ("ui.js", JS),
         "/cam.js": ("cam.js", JS), "/machining.js": ("machining.js", JS),  # studio step 4: the 3D machining view
         "/app.css": ("app.css", CSS),   # the whole design (styles/app.css)
         "/ui.css": ("ui.css", CSS), "/brand.css": ("brand.css", CSS), "/gwc-logo.svg": ("gwc-logo.svg", "image/svg+xml")}


def _file(url: str, name: str, ctype: str):
    get(url.replace(".", r"\."))(lambda req: req._static(name, ctype))


for _url, (_name, _ctype) in FILES.items():
    _file(_url, _name, _ctype)


@get(r"/fonts/poppins-(400|500|600|700)\.woff2")
def font(req, weight):
    return req._static(f"fonts/poppins-{weight}.woff2", "font/woff2")
