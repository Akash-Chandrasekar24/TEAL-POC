"""Every prompt of the app lives in app/agent/prompts/<name>.md; load() reads one. A line `{{> other}}` inside a prompt pulls in
other.md (shared pieces are written once). The reader prompt also carries the generated menu (so it always matches the library).
No app imports at the top: every module that has a prompt imports this one."""
from __future__ import annotations

import re
from functools import cache
from pathlib import Path

PROMPT_DIR = Path(__file__).parent
SKILL = Path(__file__).parent.parent / "skills" / "cad_engineer.md"


@cache
def load(name: str) -> str:
    """The prompt app/agent/prompts/<name>.md, exactly as written, with its {{> includes}} filled in."""
    text = (PROMPT_DIR / f"{name}.md").read_text(encoding="utf-8")
    return re.sub(r"\{\{> (\w+)\}\}", lambda m: load(m.group(1)), text)


def skill_text() -> str:
    """The CAD engineer skill (app/agent/skills/cad_engineer.md): how to read a drawing, recognise the part family, choose the features and
    use the tools. Both agents read it: the one that writes the build list and the SolidWorks agent."""
    return SKILL.read_text(encoding="utf-8") if SKILL.is_file() else ""


def reader_system() -> str:
    from app.domain.buildlist import menu_text
    return skill_text() + "\n\n" + (PROMPT_DIR / "reader.md").read_text(encoding="utf-8").replace("{{MENU}}", menu_text())


def repair_system() -> str:
    return (PROMPT_DIR / "repair.md").read_text(encoding="utf-8")
