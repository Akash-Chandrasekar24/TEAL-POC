"""Machining database (SQLite, storage/cam/cam.sqlite): materials, tools, cutting data, machines and G-code programs.

Seed rows come from app/cam/seed.json (generic, vendor-neutral). Loading is idempotent and never overwrites a row a person changed:
every row carries `source` ('seed' or 'user'); a re-seed only inserts what is missing.
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from pathlib import Path

from app.core import config

SEED = Path(__file__).with_name("seed.json")
_LOCK = threading.RLock()
_DB: dict = {}

SCHEMA = """
CREATE TABLE IF NOT EXISTS materials (id TEXT PRIMARY KEY, name TEXT NOT NULL, iso_group TEXT NOT NULL, source TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS tools (id TEXT PRIMARY KEY, type TEXT NOT NULL, name TEXT NOT NULL, diameter REAL, flutes INTEGER, flute_length REAL,
  overall_length REAL, tool_material TEXT, corner_radius REAL, point_angle REAL, pitch REAL, standard TEXT, source TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS cutting_data (tool_type TEXT, tool_material TEXT, iso_group TEXT, vc REAL, feed_per_d REAL, feed_min REAL, feed_max REAL,
  ap_per_d REAL, ae_per_d REAL, source TEXT NOT NULL, PRIMARY KEY (tool_type, tool_material, iso_group));
CREATE TABLE IF NOT EXISTS machines (id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL, profile TEXT NOT NULL, source TEXT NOT NULL,
  archived INTEGER NOT NULL DEFAULT 0, updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS programs (result_id TEXT, part_id TEXT, version INTEGER, job_id TEXT, machine_id TEXT, material_id TEXT, status TEXT,
  code TEXT, plan TEXT, note TEXT, author TEXT, approved_by TEXT, created REAL, PRIMARY KEY (result_id, part_id, version));
CREATE TABLE IF NOT EXISTS fusion_jobs (name TEXT PRIMARY KEY, result_id TEXT, part_id TEXT, mode TEXT, state TEXT, analysed TEXT,
  catalog TEXT, recommendation TEXT, confirmed TEXT, created REAL, updated REAL);
"""


def db_path() -> Path:
    return config.PROJECT_ROOT / "storage" / "cam" / "cam.sqlite"


def connect() -> sqlite3.Connection:
    """One shared connection per database file; the schema and the seed are applied on first use."""
    path = db_path()
    with _LOCK:
        con = _DB.get(path)
        if con is None:
            path.parent.mkdir(parents=True, exist_ok=True)
            con = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
            con.row_factory = sqlite3.Row
            con.executescript(SCHEMA)
            ingest_seed(con)
            _DB[path] = con
        return con


def ingest_seed(con: sqlite3.Connection, seed: Path = SEED) -> dict:
    """Load the cooked seed data. INSERT OR IGNORE: rows a person edited (source 'user') or already loaded stay as they are."""
    data = json.loads(seed.read_text(encoding="utf-8"))
    n = {}
    cur = con.executemany("INSERT OR IGNORE INTO materials VALUES (?,?,?, 'seed')", [(m["id"], m["name"], m["group"]) for m in data["materials"]])
    n["materials"] = cur.rowcount
    cur = con.executemany("INSERT OR IGNORE INTO tools VALUES (?,?,?,?,?,?,?,?,?,?,?,?, 'seed')", [tuple(t) for t in data["tools"]])
    n["tools"] = cur.rowcount
    cur = con.executemany("INSERT OR IGNORE INTO cutting_data VALUES (?,?,?,?,?,?,?,?,?, 'seed')", [tuple(c) for c in data["cutting_data"]])
    n["cutting_data"] = cur.rowcount
    now = time.time()
    cur = con.executemany("INSERT OR IGNORE INTO machines VALUES (?,?,?,?, 'seed', 0, ?)",
                          [(m["id"], m["name"], m["kind"], json.dumps(m), now) for m in data["machines"]])
    n["machines"] = cur.rowcount
    return n


def rows(sql: str, args=()) -> list[dict]:
    return [dict(r) for r in connect().execute(sql, args).fetchall()]


# ------------------------------------------------------------------ Fusion jobs (what Fusion offered, what was recommended and confirmed)
def record_fusion_job(name: str, result_id, part_id, mode: str, *, state: str | None = None, analysed: str | None = None,
                      catalog=None, recommendation=None, confirmed=None) -> None:
    """One row per Fusion job; later calls fill in what is new (the catalog Fusion listed, the recommendation, the confirmed choice,
    the state). The inbox folder keeps the files; this is the record that outlives it."""
    now = time.time()
    with _LOCK:
        con = connect()
        con.execute("INSERT OR IGNORE INTO fusion_jobs (name, result_id, part_id, mode, state, created, updated) VALUES (?,?,?,?,?,?,?)",
                    (name, result_id, part_id, mode, state or "waiting", now, now))
        fields = {"state": state, "analysed": analysed, "catalog": catalog, "recommendation": recommendation, "confirmed": confirmed}
        for k, v in fields.items():
            if v is not None:
                con.execute(f"UPDATE fusion_jobs SET {k}=?, updated=? WHERE name=?", (v if isinstance(v, str) else json.dumps(v, default=str), now, name))
        row = con.execute("SELECT result_id, part_id, mode, state FROM fusion_jobs WHERE name=?", (name,)).fetchone()
    from app.agents import supervisor                                            # the main agent sees every Fusion stage
    stage = "configure" if confirmed is not None else "recommend" if recommendation is not None else \
        "fusion_analyse" if row["mode"] == "analyse" else "generate_cam"
    supervisor.note(row["result_id"], row["part_id"], stage, "confirmed" if confirmed is not None else
                    "recommended" if recommendation is not None and state is None else row["state"])


def fusion_jobs(result_id: str, part_id: str | None = None) -> list[dict]:
    sql, args = "SELECT * FROM fusion_jobs WHERE result_id=?", [result_id]
    if part_id:
        sql, args = sql + " AND part_id=?", args + [part_id]
    return rows(sql + " ORDER BY created DESC", tuple(args))


# ------------------------------------------------------------------ lookups
def materials() -> list[dict]:
    return rows("SELECT * FROM materials ORDER BY iso_group, name")


def material(mid: str) -> dict:
    found = rows("SELECT * FROM materials WHERE id=?", (mid,))
    if not found:
        raise ValueError(f"Unknown material {mid!r}: choose one from the list")
    return found[0]


def tools(kind: str | None = None) -> list[dict]:
    return rows("SELECT * FROM tools WHERE type=? ORDER BY diameter", (kind,)) if kind else rows("SELECT * FROM tools ORDER BY type, diameter")


def cutting(tool: dict, group: str) -> dict:
    """Cutting data for this tool in this ISO material group (tool type + tool material), or the same type in any tool material."""
    found = rows("SELECT * FROM cutting_data WHERE tool_type=? AND tool_material=? AND iso_group=?", (tool["type"], tool["tool_material"], group)) or \
        rows("SELECT * FROM cutting_data WHERE tool_type=? AND iso_group=?", (tool["type"], group))
    if not found:
        raise ValueError(f"No cutting data for a {tool['type'].replace('_', ' ')} in ISO group {group}")
    return found[0]


# ------------------------------------------------------------------ tools a person adds to the library
TOOL_TYPES = {"end_mill", "face_mill", "drill", "spot_drill", "tap", "centre_drill", "turn_rough", "turn_finish", "turn_groove", "turn_bore"}
TOOL_MATERIALS = {"carbide", "hss", "hss_e", "cermet", "ceramic", "cbn", "pcd"}


def save_tool(t: dict, tid: str | None = None) -> dict:
    """A person's tool: checked sizes; it has cutting data through its type (a new tool material falls back to its type's data)."""
    if not isinstance(t, dict):
        raise ValueError("Send the tool as an object")
    kind = t.get("type")
    if kind not in TOOL_TYPES:
        raise ValueError(f"Tool type must be one of {sorted(TOOL_TYPES)}")
    name = str(t.get("name", "")).strip()
    if not 2 <= len(name) <= 120:
        raise ValueError("Give the tool a name (2-120 characters)")
    def num(key, lo, hi, need=False):
        v = t.get(key)
        if v in (None, "") and not need:
            return 0.0
        if not isinstance(v, (int, float)) or isinstance(v, bool) or not lo <= v <= hi:
            raise ValueError(f"Tool {key.replace('_', ' ')} must be a number from {lo:g} to {hi:g}")
        return float(v)
    turning = kind.startswith("turn")
    row = {"type": kind, "name": name, "diameter": num("diameter", 0.1, 500, not turning or kind in ("turn_groove", "turn_bore")),
           "flutes": int(num("flutes", 1, 20, kind in ("end_mill", "face_mill")) or 1),
           "flute_length": num("flute_length", 0.1, 1000, kind in ("end_mill", "drill", "tap")),
           "overall_length": num("overall_length", 1, 1500, kind in ("end_mill", "drill", "tap", "spot_drill")),
           "tool_material": str(t.get("tool_material") or "carbide"), "corner_radius": num("corner_radius", 0, 50),
           "point_angle": num("point_angle", 0, 180), "pitch": num("pitch", 0.1, 10, kind == "tap"), "standard": str(t.get("standard") or "")[:80]}
    if row["tool_material"] not in TOOL_MATERIALS:
        raise ValueError(f"Tool material must be one of {sorted(TOOL_MATERIALS)}")
    if row["overall_length"] and row["flute_length"] > row["overall_length"]:
        raise ValueError("The flute length cannot be longer than the tool")
    if tid:
        old = rows("SELECT source FROM tools WHERE id=?", (tid,))
        if old and old[0]["source"] == "seed":
            tid = None                                                        # a library tool is never changed: the edit is a new tool
    tid = tid or "u-" + re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:30] + "-" + hex(int(time.time() * 1000))[-5:]
    connect().execute("INSERT OR REPLACE INTO tools VALUES (?,?,?,?,?,?,?,?,?,?,?,?, 'user')",
                      (tid, row["type"], row["name"], row["diameter"], row["flutes"], row["flute_length"], row["overall_length"],
                       row["tool_material"], row["corner_radius"], row["point_angle"], row["pitch"], row["standard"]))
    return rows("SELECT * FROM tools WHERE id=?", (tid,))[0]


def delete_tool(tid: str) -> dict:
    found = rows("SELECT source FROM tools WHERE id=?", (tid,))
    if not found:
        raise ValueError("No such tool")
    if found[0]["source"] == "seed":
        raise ValueError("Library tools cannot be deleted; add your own instead")
    connect().execute("DELETE FROM tools WHERE id=?", (tid,))
    return {"id": tid, "deleted": True}


# ------------------------------------------------------------------ machines (a person adds, edits, archives)
MACHINE_FIELDS = {"name": str, "kind": str, "units": str, "axes": int, "travel": dict, "max_rpm": float, "min_rpm": float, "max_feed": float,
                  "rapid": float, "tool_slots": int, "tool_change": str, "arc": str, "canned_cycles": bool, "tool_length_comp": bool,
                  "line_numbers": bool, "line_step": int, "decimals": int, "comment": str, "work_offsets": list, "codes": dict, "start": list,
                  "tool_change_block": list, "home": list, "end": list, "extra_codes": list, "css": list, "css_limit": str, "rpm_mode": list,
                  "feed_per_rev": str, "feed_per_min": str}
CHOICES = {"kind": {"mill", "lathe"}, "units": {"mm"}, "tool_change": {"auto", "manual"}, "arc": {"ijk", "r", "lines"}, "comment": {"paren", "semicolon"}}


def machines(include_archived: bool = False) -> list[dict]:
    out = []
    for r in rows("SELECT * FROM machines" + ("" if include_archived else " WHERE archived=0") + " ORDER BY source DESC, name"):
        m = json.loads(r["profile"])
        m.update(id=r["id"], source=r["source"], archived=bool(r["archived"]))
        out.append(m)
    return out


def machine(mid: str) -> dict:
    found = [m for m in machines(True) if m["id"] == mid]
    if not found:
        raise ValueError(f"Unknown machine {mid!r}")
    return found[0]


def validate_machine(m: dict) -> dict:
    """A person's machine: only known fields, right types and choices, sane limits. Missing fields come from the generic template of its kind."""
    if not isinstance(m, dict):
        raise ValueError("Send the machine as an object")
    kind = m.get("kind")
    if kind not in CHOICES["kind"]:
        raise ValueError("Machine kind must be 'mill' or 'lathe'")
    base = machine("generic-mill-iso" if kind == "mill" else "generic-lathe-iso")
    out = {k: v for k, v in base.items() if k in MACHINE_FIELDS}
    for key, value in m.items():
        if key not in MACHINE_FIELDS or value is None:
            continue
        want = MACHINE_FIELDS[key]
        if want is float and isinstance(value, (int, float)) and not isinstance(value, bool):
            value = float(value)
        elif want is int and isinstance(value, (int, float)) and not isinstance(value, bool) and float(value).is_integer():
            value = int(value)
        if not isinstance(value, want):
            raise ValueError(f"Machine field {key!r} must be {want.__name__}")
        if key in CHOICES and value not in CHOICES[key]:
            raise ValueError(f"Machine field {key!r} must be one of {sorted(CHOICES[key])}")
        if want is list and not all(isinstance(x, str) and len(x) <= 200 for x in value):
            raise ValueError(f"Machine field {key!r} must be a list of text lines")
        if want is dict and not all(isinstance(v, (str, int, float)) for v in value.values()):
            raise ValueError(f"Machine field {key!r} must map names to values")
        out[key] = value
    name = str(out.get("name", "")).strip()
    if not 2 <= len(name) <= 120:
        raise ValueError("Give the machine a name (2-120 characters)")
    out["name"] = name
    if not 0 < out["min_rpm"] < out["max_rpm"] <= 100000:
        raise ValueError("Spindle speeds: 0 < minimum < maximum <= 100000 rpm")
    if not 0 < out["max_feed"] <= 100000 or not 0 < out["rapid"] <= 200000:
        raise ValueError("Feed rates must be positive mm/min")
    axes = ("x", "y", "z") if kind == "mill" else ("x", "z")
    if not all(isinstance(out["travel"].get(a), (int, float)) and 0 < out["travel"][a] <= 10000 for a in axes):
        raise ValueError(f"Give the travel of every axis ({', '.join(axes)}) in mm")
    if not 0 <= out["decimals"] <= 5:
        raise ValueError("Decimals must be 0-5")
    if not all(re.fullmatch(r"[GM]\d{1,3}(\.\d)?", c) for c in out.get("extra_codes", [])):
        raise ValueError("Extra codes look like G65 or M98")
    if not out.get("work_offsets"):
        raise ValueError("Give at least one work offset (e.g. G54)")
    return out


def save_machine(m: dict, mid: str | None = None) -> dict:
    prof = validate_machine(m)
    if mid:
        old = machine(mid)
        if old["source"] == "seed":
            mid = None                                                          # a generic template is never changed: the edit becomes the person's own machine
    mid = mid or re.sub(r"[^a-z0-9]+", "-", prof["name"].lower()).strip("-")[:40] + "-" + hex(int(time.time() * 1000))[-5:]
    connect().execute("INSERT OR REPLACE INTO machines VALUES (?,?,?,?, 'user', 0, ?)", (mid, prof["name"], prof["kind"], json.dumps(prof), time.time()))
    return machine(mid)


def delete_machine(mid: str) -> dict:
    """A machine an approved program was made for is archived (the record must still say which machine); otherwise it is deleted."""
    m = machine(mid)
    if m["source"] == "seed":
        raise ValueError("The generic machines cannot be deleted; add your own machine instead")
    used = rows("SELECT 1 FROM programs WHERE machine_id=? AND status='approved' LIMIT 1", (mid,))
    if used:
        connect().execute("UPDATE machines SET archived=1 WHERE id=?", (mid,))
        return {"id": mid, "archived": True}
    connect().execute("DELETE FROM machines WHERE id=?", (mid,))
    return {"id": mid, "deleted": True}


# ------------------------------------------------------------------ programs: every save is a new version
def program_versions(rid: str, part_id: str) -> list[dict]:
    out = rows("SELECT result_id, part_id, version, job_id, machine_id, material_id, status, note, author, approved_by, created FROM programs "
               "WHERE result_id=? AND part_id=? ORDER BY version DESC", (rid, part_id))
    return out


def latest_programs(limit: int = 200) -> list[dict]:
    """The newest version of every program (one row per drawing and part), newest first, with how many versions it has."""
    return rows("SELECT p.result_id, p.part_id, p.version, p.machine_id, p.material_id, p.status, p.note, p.author, p.approved_by, p.created, "
                "c.n AS versions FROM programs p JOIN (SELECT result_id, part_id, MAX(version) AS v, COUNT(*) AS n FROM programs "
                "GROUP BY result_id, part_id) c ON c.result_id = p.result_id AND c.part_id = p.part_id AND c.v = p.version "
                "ORDER BY p.created DESC LIMIT ?", (int(limit),))


def program(rid: str, part_id: str, version: int | None = None) -> dict | None:
    sql = "SELECT * FROM programs WHERE result_id=? AND part_id=?" + (" AND version=?" if version else "") + " ORDER BY version DESC LIMIT 1"
    found = rows(sql, (rid, part_id, version) if version else (rid, part_id))
    if not found:
        return None
    p = found[0]
    p["plan"] = json.loads(p["plan"]) if p["plan"] else None
    return p


def save_program(rid: str, part_id: str, job_id: str, machine_id: str, material_id: str, code: str, plan: dict | None, note: str,
                 author: str = "designer", status: str = "draft") -> dict:
    with _LOCK:
        con = connect()
        last = con.execute("SELECT MAX(version) FROM programs WHERE result_id=? AND part_id=?", (rid, part_id)).fetchone()[0] or 0
        con.execute("INSERT INTO programs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", (rid, part_id, last + 1, job_id, machine_id, material_id, status, code,
                                                                                json.dumps(plan) if plan is not None else None, note[:300], author[:80], None, time.time()))
    from app.agents import supervisor
    supervisor.note(rid, part_id, "approve", "draft")                           # a program is ready: the person approves it
    return program(rid, part_id, last + 1)


def approve_program(rid: str, part_id: str, version: int, who: str) -> dict:
    p = program(rid, part_id, version)
    if not p:
        raise ValueError("No such program version")
    latest = program(rid, part_id)
    if latest["version"] != version:
        raise ValueError("Approve the latest version (a newer one was saved)")
    connect().execute("UPDATE programs SET status='approved', approved_by=? WHERE result_id=? AND part_id=? AND version=?", (who[:80], rid, part_id, version))
    from app.agents import supervisor
    supervisor.note(rid, part_id, "done", "approved")
    return program(rid, part_id, version)
