"""The RECOMMENDATION before anything is machined: after Fusion has read the part and listed what it offers (an 'analyse' job), the
agent recommends the Fusion machine, the material, the face / rough / finish tools and the stock, each with its reason. A person
confirms or changes it; then the rules build the job in Fusion with exactly those choices.

FUSION FIRST, the app's database as the fallback (user's decision 2026-12-02): the tools come from Fusion's own libraries (each keeps
its library + index, so Fusion machines with that very tool); a tool type Fusion has none of comes from the database. The machine is
Fusion's (its post); its speed / feed / travel limits come from the database's machine of the same kind, since Fusion's API does not
give them. The material and its cutting data are the database's (validated data: the model never sets a speed or a feed).

Every field is checked in code: ids must exist, a lathe only for a turned part, tools of the right type that reach the depth and fit the
corners, Fusion names only from Fusion's own lists. A field that fails takes the rule's value (and says so). With no model (or
FUSION_AGENT=off) the rules make the whole recommendation."""
from __future__ import annotations

import json
import os

from app.agents.prompts import load as load_prompt
from app.integrations.fusion import fusion_planner as planner

PROMPT = load_prompt("fusion_recommend")
HOLDER_MM = planner.HOLDER_MM


def tool_pool(catalog: dict, db_tools: list) -> tuple[list, str]:
    """The tools to choose from: Fusion's (from_fusion), plus the database's for every tool type Fusion has none of.
    Returns (tools, source): source "fusion" | "fusion + database" | "database"."""
    fz = planner.from_fusion(catalog.get("tools"))
    have = {t["type"] for t in fz}
    extra = [{**t, "source": "database"} for t in db_tools if t["type"] not in have]
    return fz + extra, ("fusion" if fz and not extra else "fusion + database" if fz else "database")


def shop_catalog(db, pool: list | None = None) -> dict:
    """What the recommendation chooses from: the database's machines (their limits) and materials, and the tool pool's mills."""
    return {"machines": [{k: m.get(k) for k in ("id", "name", "kind", "travel", "max_rpm", "min_rpm", "max_feed", "tool_change", "canned_cycles")}
                         for m in db.machines()],
            "materials": [{k: m.get(k) for k in ("id", "name", "iso_group")} for m in db.materials()],
            "tools": [{k: t.get(k) for k in ("id", "type", "name", "diameter", "flute_length", "overall_length", "source")}
                      for t in (pool if pool is not None else db.tools()) if t["type"] in ("end_mill", "face_mill")]}


def fusion_machine(catalog: dict, turned: bool) -> dict | None:
    """Fusion's machine for this part: a lathe for a turned part, else a mill (told apart by their names); one with a post first."""
    def lathe(m):
        return any(w in f"{m.get('vendor', '')} {m.get('model', '')} {m.get('description', '')}".lower() for w in ("lathe", "turn"))
    fit = [m for m in catalog.get("machines") or [] if lathe(m) == turned]
    return max(fit, key=lambda m: bool(m.get("has_post")), default=None)


def stock_box(size: list, stock: dict) -> list:
    """The raw stock, L x W x H in mm: the part's size plus the allowances (H along its thinnest side, the one facing the spindle)."""
    axis = min(range(3), key=lambda i: size[i])
    l, w = (size[i] + 2 * stock.get("side", 2) for i in range(3) if i != axis)
    return [round(l, 1), round(w, 1), round(size[axis] + stock.get("top", 1) + stock.get("bottom", 0), 1)]


def _fits(machine: dict, size: list) -> bool:
    tr = machine.get("travel") or {}
    dims = sorted(size)
    return all(tr.get(a, 1e9) >= d + 4 for a, d in zip(("z", "y", "x"), dims))


def rules(features: dict, catalog: dict, shop: dict, material_text: str, tools_full: list, cutting: list, guess_material) -> dict:
    """The rule-based recommendation (also what replaces any field the model gets wrong)."""
    turned = bool(features.get("turned"))
    kind = "lathe" if turned else "mill"
    machines = [m for m in shop["machines"] if m["kind"] == kind] or [m for m in shop["machines"] if m["kind"] == "mill"]
    fit = [m for m in machines if kind == "lathe" or _fits(m, features["size"])] or machines
    machine = max(fit, key=lambda m: (m.get("tool_change") == "auto", bool(m.get("canned_cycles")), m.get("max_rpm") or 0))
    material_id, material_why = guess_material(material_text)
    material = next((m for m in shop["materials"] if m["id"] == material_id), shop["materials"][0])
    tools, box = {}, None
    if machine["kind"] == "mill":
        p = planner.plan(features, {**material, "group": material["iso_group"]}, machine, tools_full, cutting)
        tools = {k: p["choice"]["tools"][k] for k in ("face", "rough", "finish")}
        box = stock_box(features["size"], p["choice"].get("stock") or {})
    stock = _stock_material(material["name"], catalog.get("materials") or [])
    fm = fusion_machine(catalog, turned)
    fusion_why = (f"Fusion's {fm.get('vendor', '')} {fm.get('model', '')}".strip() + (", with its post." if fm.get("has_post") else ".")
                  if fm else "Fusion lists no machine of this kind: the generic post is used.")
    return {"machine_id": machine["id"], "material_id": material["id"], "tools": tools, "fusion_machine_url": fm["url"] if fm else None,
            "stock_material": stock, "stock_box": box,
            "reasons": {"machine": f"{'Turned part: a lathe' if turned else 'A mill'} whose travel holds the {' x '.join(f'{v:g}' for v in features['size'])} mm part. "
                                   + fusion_why + f" Speed and feed limits: {machine['name']}.",
                        "material": material_why,
                        "tools": "The rules: face mill for a part 25 mm or wider, the biggest end mill up to a third of the width that reaches "
                                 "the depth for roughing, and one whose radius fits the inside corners for finishing." if tools else "",
                        "fusion": f"Fusion's stock material '{stock}' matches the material." if stock else "No matching Fusion stock material."},
            "source": "rules", "notes": []}


def _stock_material(name: str, fusion_materials: list) -> str | None:
    words = {w for w in "".join(c if c.isalnum() else " " for c in name.lower()).split() if len(w) >= 4}
    return next((m for m in fusion_materials if words & {w for w in "".join(c if c.isalnum() else " " for c in m.lower()).split()}), None)


def check(rec: dict, base: dict, features: dict, catalog: dict, shop: dict) -> dict:
    """The model's recommendation with every invalid field replaced by the rule's value (noted)."""
    notes = []
    machines = {m["id"]: m for m in shop["machines"]}
    materials = {m["id"] for m in shop["materials"]}
    tools = {t["id"]: t for t in shop["tools"]}
    out = {**base, "source": "ai", "reasons": {**base["reasons"], **{k: str(v)[:400] for k, v in (rec.get("reasons") or {}).items()}}}
    m = machines.get(rec.get("machine_id"))
    turned = bool(features.get("turned"))
    if m and (m["kind"] == "lathe") == turned:
        out["machine_id"] = m["id"]
    else:
        notes.append(f"machine {rec.get('machine_id')!r} does not suit this part: the rule's {base['machine_id']} is used")
        out["reasons"]["machine"] = base["reasons"]["machine"]
    if rec.get("material_id") in materials:
        out["material_id"] = rec["material_id"]
    else:
        notes.append(f"material {rec.get('material_id')!r} is not in the shop's list: the rule's {base['material_id']} is used")
        out["reasons"]["material"] = base["reasons"]["material"]
    size = features["size"]
    depth = min(size)
    width = sorted(size)[1]
    rmin = features.get("inside_corner_min_radius")
    ok = {"face": lambda t: t["type"] in ("face_mill", "end_mill"),
          "rough": lambda t: t["type"] == "end_mill" and t["overall_length"] - HOLDER_MM >= depth and t["diameter"] <= width,
          "finish": lambda t: t["type"] == "end_mill" and t["overall_length"] - HOLDER_MM >= depth and (rmin is None or t["diameter"] / 2 <= rmin - 0.05)}
    out["tools"] = dict(base["tools"])
    if machines[out["machine_id"]]["kind"] == "mill":
        for role, good in ok.items():
            t = tools.get(((rec.get("tools") or {}).get(role)))
            if t and good(t):
                out["tools"][role] = t["id"]
            elif (rec.get("tools") or {}).get(role):
                notes.append(f"{role} tool {rec['tools'][role]!r} does not suit this part: the rule's {base['tools'].get(role)} is used")
    else:
        out["tools"] = {}
    urls = {x.get("url") for x in catalog.get("machines") or []}
    out["fusion_machine_url"] = rec.get("fusion_machine_url") if rec.get("fusion_machine_url") in urls else base["fusion_machine_url"]
    out["stock_material"] = rec.get("stock_material") if rec.get("stock_material") in (catalog.get("materials") or []) else base["stock_material"]
    out["notes"] = notes
    return out


def recommend(features: dict, catalog: dict, material_text: str, llm=None) -> dict:
    """The recommendation for one analysed part: the model's (checked), else the rules'. It carries the tool pool it chose from."""
    from app.db import cam as db
    from app.domain.cam.service import guess_material
    pool, source = tool_pool(catalog, db.tools())
    shop = shop_catalog(db, pool)
    base = rules(features, catalog, shop, material_text, pool, db.rows("SELECT * FROM cutting_data"), guess_material)
    return {**_model(base, features, catalog, shop, material_text, llm), "tool_source": source, "pool": pool}


def _model(base, features, catalog, shop, material_text, llm):
    if llm is None:
        if os.getenv("FUSION_AGENT", "on").strip().lower() in ("off", "0", "false", "no"):
            return base
        try:
            from app.core import config
            from app.llm import make_client
            llm = make_client(config.WORKER_LLM_PROVIDER, reasoning_effort="medium")
        except Exception as ex:
            return {**base, "notes": [f"no model available ({ex}): the rules recommend"]}
    context = {"part": {k: features.get(k) for k in ("size", "holes", "inside_corner_min_radius", "turned")}, "drawing_material": material_text,
               "fusion": {"machines": catalog.get("machines"), "materials": catalog.get("materials")}, "shop": shop}
    try:
        reply = llm.generate_json(PROMPT, [json.dumps(context, ensure_ascii=False, default=str)])
        rec = reply.data if isinstance(reply.data, dict) else {}
    except Exception as ex:
        return {**base, "notes": [f"the model call failed ({ex}): the rules recommend"[:300]]}
    return check(rec, base, features, catalog, shop)
