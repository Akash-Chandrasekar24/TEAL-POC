"""Pinned drawings: a drawing whose reading, review, SolidWorks builds and machining were verified is pinned to that result. Uploading the
identical drawing again (the same file bytes) opens the pinned result at once, with everything already done, instead of reading it again.

    python -m app.services.pins pin <result_id> [note]     pin a verified result (its uploaded files are the key)
    python -m app.services.pins unpin <result_id>
    python -m app.services.pins list
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from app.core import config

PINS = config.PROJECT_ROOT / "storage" / "pins.json"


def _load() -> dict:
    try:
        return json.loads(PINS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(pins: dict) -> None:
    PINS.parent.mkdir(parents=True, exist_ok=True)
    tmp = PINS.with_suffix(".tmp")
    tmp.write_text(json.dumps(pins, indent=1), encoding="utf-8")
    tmp.replace(PINS)


def key(shas: list[str]) -> str:
    return ",".join(shas)


def file_shas(paths) -> list[str]:
    """sha256 of each uploaded file's bytes, in upload order: the pin key (independent of how pages are made from the files)."""
    import hashlib
    return [hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in paths]


def uploads_of(rid: str) -> list[Path]:
    folder = config.PROJECT_ROOT / "storage" / "uploads" / rid
    return sorted((p for p in folder.glob("*") if p.is_file()), key=lambda p: int(p.name.split("_", 1)[0]) if p.name.split("_", 1)[0].isdigit() else 0)


def pinned_for(shas: list[str]) -> str | None:
    """The pinned result for these uploaded files, when its stored result still exists."""
    entry = _load().get(key(shas))
    if entry and (config.PROJECT_ROOT / "storage" / "web" / f"{entry['result_id']}.json").is_file():
        return entry["result_id"]
    return None


def pin(rid: str, note: str = "") -> dict:
    result = json.loads((config.PROJECT_ROOT / "storage" / "web" / f"{rid}.json").read_text(encoding="utf-8"))
    files = uploads_of(rid)
    if not files:
        raise ValueError("This result has no uploaded files to pin")
    shas = file_shas(files)
    pins = _load()
    pins[key(shas)] = {"result_id": rid, "note": note, "sources": [p.get("source") for p in result["pages"]], "pinned": time.strftime("%Y-%m-%d %H:%M")}
    _save(pins)
    return pins[key(shas)]


def unpin(rid: str) -> int:
    pins = _load()
    keep = {k: v for k, v in pins.items() if v["result_id"] != rid}
    _save(keep)
    return len(pins) - len(keep)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "list"
    if cmd == "pin":
        print(pin(sys.argv[2], " ".join(sys.argv[3:])))
    elif cmd == "unpin":
        print(unpin(sys.argv[2]), "removed")
    else:
        for k, v in _load().items():
            print(v["result_id"], v["sources"], v["pinned"], v["note"])
