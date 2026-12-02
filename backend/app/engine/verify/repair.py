"""Repair by code: the verification agent's measured errors fixed directly in the build list, without asking the AI to interpret them.

For every printed dimension the model got wrong ("printed E, the model measures M"):
1. A wrong number: a parameter of the list holds exactly M (the writer misread or mistyped it) -> it becomes E.
2. A wrong position: the measurement sheet says which feature sits at M (a cylinder whose centre / end is at M). Every list item that
   builds there (a boss and the hole through it) is found from the app's own offline prediction of where each item puts or removes
   material; each of its position numbers is tried at +/- (E - M) and kept only when the prediction shows the item moved by exactly
   E - M along the measured axis and nowhere else. Nothing is guessed: a change that cannot prove itself is not made.
What cannot be placed is left for the AI (with the verifier's words), as before.
"""
from __future__ import annotations

import copy
import json

TOL = 0.05
POSITION_KEYS = {"x", "y", "z", "u", "v", "cx", "cy", "offset", "entry_height", "height_at", "at", "centre_x", "centre_y", "at_u", "plane_z", "plane_height", "across"}


def _leaves(obj, path=()):
    """(path, value) of every number in a JSON structure."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _leaves(v, path + (k,))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _leaves(v, path + (i,))
    elif isinstance(obj, (int, float)) and not isinstance(obj, bool):
        yield path, float(obj)


def _set(obj, path, value):
    for k in path[:-1]:
        obj = obj[k]
    obj[path[-1]] = round(value, 4)


def _boxes(draft: dict) -> dict | None:
    """Item id -> predicted world box (what it adds or removes), from the app's own offline preparation; None if the list does not prepare."""
    from app.domain.features.extents import cut_box, feature_box
    from app.domain.buildlist.buildlist import BuildList
    from app.engine.runner.runner import prepare
    try:
        prepared = prepare(BuildList.model_validate(draft))
    except Exception:                                                          # noqa: BLE001 - an unpreparable change is simply not taken
        return None
    out = {}
    for p in prepared:
        b = feature_box(p.feature) or cut_box(p.feature)
        if b is not None:
            out[p.item.id] = b
    return out


def _centre(box, i):
    return (box[0][i] + box[1][i]) / 2


def _places(sheet: dict, value: float) -> list[dict]:
    """Features of the measured model that sit at `value`: a cylinder whose centre coordinate, start or end along its axis is there."""
    hits = []
    for c in sheet.get("cylinders_and_arcs", []):
        for name, v in c["centre"].items():
            if abs(float(v) - value) <= TOL:
                hits.append({"axis_index": "xyz".index(name), "cyl": c, "what": "centre"})
    return hits


def repair(draft: dict, wrong: list[dict], sheet: dict) -> tuple[dict, list[str], list[dict]]:
    """(repaired draft, what was changed, the wrong dimensions left for the AI)."""
    new = copy.deepcopy(draft)
    applied, left = [], []
    base_boxes = _boxes(new)
    if base_boxes is None:
        return draft, [], wrong
    # the model's frame is measured from its minimum corner; the prediction from the drawing frame: line them up by the predicted union
    lo = [min(b[0][i] for b in base_boxes.values()) for i in range(3)]
    for d in wrong:
        try:
            exp, meas = float(d.get("expected")), float(d.get("measured"))
        except (TypeError, ValueError):
            left.append(d)
            continue
        delta = exp - meas
        if abs(delta) <= TOL:
            continue
        done = False
        # 1. a parameter holding exactly the measured value: the number itself was wrong
        exact = [(item, path) for item in new["items"] for path, v in _leaves(item.get("params", {})) if abs(v - meas) <= 1e-6
                 and path[-1] not in ("count",)]
        if len(exact) == 1:
            item, path = exact[0]
            _set(item["params"], path, exp)
            if _boxes(new) is not None:
                applied.append(f"{item['id']} {'.'.join(map(str, path))}: {meas:g} -> {exp:g} ({d.get('text')})")
                done = True
            else:
                _set(item["params"], path, meas)
        # 2. a position: move the items that build the feature sitting at the measured value
        orphan = False
        if not done:
            for place in _places(sheet, meas):
                axis = place["axis_index"]
                cyl = place["cyl"]
                k = "xyz".index(cyl["axis"])
                others = [j for j in range(3) if j != k]
                movers = []
                for item in new["items"]:
                    b = base_boxes.get(item["id"])
                    if b is None:
                        continue
                    # coaxial with the measured cylinder (its centre across the axis), in the model's frame
                    if all(abs((_centre(b, j) - lo[j]) - float(cyl["centre"]["xyz"[j]])) <= 0.5 for j in others):
                        movers.append(item)
                if not movers:
                    orphan = True                                               # the model has the feature, but no list item builds it
                moved = []
                for item in movers:
                    for path, v in list(_leaves(item.get("params", {}))):
                        if path[-1] not in POSITION_KEYS:
                            continue
                        for step in (delta, -delta):
                            _set(item["params"], path, v + step)
                            after = _boxes(new)
                            ok = after is not None and item["id"] in after and all(
                                abs((_centre(after[item["id"]], j) - _centre(base_boxes[item["id"]], j)) - (delta if j == axis else 0.0)) <= TOL
                                for j in range(3))
                            if ok:
                                moved.append(f"{item['id']} {'.'.join(map(str, path))}: {v:g} -> {v + step:g}")
                                break
                            _set(item["params"], path, v)
                        else:
                            continue
                        break
                if moved:
                    applied += [f"{m} (moves {d.get('feature') or d.get('text')} from {meas:g} to {exp:g})" for m in moved]
                    base_boxes = _boxes(new) or base_boxes
                    done = True
                    break
        if not done:
            left.append({**d, "not_in_list": True} if orphan else d)
    if applied:
        for item in new["items"]:
            if any(a.startswith(item["id"] + " ") for a in applied):
                item["note"] = (str(item.get("note") or "") + " Corrected from the built model's measurement.").strip()
    return new, applied, left
