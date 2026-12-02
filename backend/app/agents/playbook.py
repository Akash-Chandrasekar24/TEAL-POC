"""Drawing playbooks (app/agent/playbooks/*.yml): an engineer's reading notes for known drawings, matched by the sha256 of the uploaded
file. The build-list writer and the SolidWorks agent get the matching entry (and on an assembly sheet the matching part) as text."""
from __future__ import annotations

from pathlib import Path

import yaml

FOLDER = Path(__file__).parent / "playbooks"


def _files() -> list[dict]:
    return [yaml.safe_load(f.read_text(encoding="utf-8")) or {} for f in sorted(FOLDER.glob("*.yml"))]


def entries() -> list[dict]:
    return [d for book in _files() for d in book.get("drawings", [])]


def _note() -> str:
    return " ".join(book["note"] for book in _files() if book.get("note"))


def find(shas: list[str], part_name: str = "") -> tuple[dict, dict | None] | None:
    """(drawing entry, part entry or None) for these uploaded files; None when no playbook matches."""
    for d in entries():
        if set(d.get("files", [])) & set(shas):
            name = part_name.lower()
            part = next((p for p in d.get("parts", []) if any(w in name for w in p.get("match", []))), None)
            return d, part
    return None


def _block(title: str, e: dict) -> list[str]:
    lines = [f"### {title}"]
    for key in ("what", "frame"):
        if e.get(key):
            lines.append(f"{key.capitalize()}: {e[key]}")
    if e.get("sizes"):
        lines.append("What each printed size means:")
        lines += [f"- {k}: {v}" for k, v in e["sizes"].items()]
    for key, label in (("derived", "Not printed (derived / read to scale, mark them so)"), ("build_order", "Build order"),
                       ("traps", "Traps that broke earlier builds"), ("ask_if_unreadable", "Not printed: ask, do not guess"),
                       ("checks", "The finished part must pass")):
        if e.get(key):
            lines.append(label + ":")
            lines += [f"- {x}" for x in e[key]]
    return lines


def text(shas: list[str], part_name: str = "") -> str:
    """The playbook for this drawing (and part) as reading notes, or '' when none matches."""
    hit = find(shas, part_name)
    if not hit:
        return ""
    d, part = hit
    lines = ["", "## Playbook for this drawing (an engineer's reading notes: use them, but still read every view and every printed size)"]
    if _note():
        lines.append(_note())
    lines += _block(f"{d['id']}: {d.get('title', '')}", {k: v for k, v in d.items() if k != "parts"})
    if part:
        lines += _block(f"This part: {part_name}", part)
    return "\n".join(lines) + "\n"


def for_result(rid: str, part_name: str = "") -> str:
    """The playbook text for a stored result's uploaded files."""
    from app.services.pins import file_shas, uploads_of
    try:
        return text(file_shas(uploads_of(rid)), part_name)
    except OSError:
        return ""


if __name__ == "__main__":
    assert find(["4ce807a3581742733aacb5814a3d4e5c84672f3730ae675f9fd9b03f93098c3b"])[0]["id"] == "image_9"
    eng = ["14d346e20cdfb00b3f845744c1a9ad4aba1ab61fbee84e58764f99184bf95e35"]
    assert find(eng, "Connecting rod cap")[1]["match"] == ["cap"] and find(eng, "Connecting Rod")[1]["match"] == ["rod"]
    assert find(eng, "Crankshaft")[1]["match"] == ["crank"] and find(["nope"]) is None
    assert "19: top of the pads" in text(["4ce807a3581742733aacb5814a3d4e5c84672f3730ae675f9fd9b03f93098c3b"])
    print("ok")
