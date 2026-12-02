"""Verification agent: the BUILT 3D model against the DRAWING, after every part build.

1. Measured (no AI): the SolidWorks mesh is sliced along X, Y and Z; true circles and arcs are fitted (mesh vertices lie on the real surface,
   so radii and centres come out exact); flat faces give the levels along each axis. Every dimension printed for the part on the drawing
   is then looked for in the model: a diameter among the circles, a radius among the arcs, a length among the distances between flat
   faces, the overall sizes, and the distances from circle centres to faces and between centres.
2. Looked at (AI): the model rendered in the standard views next to the part's crop of the drawing; the vision model lists concrete
   differences (a missing / extra / wrongly shaped feature), each with the view it is seen in and the fix.

The report goes back to the build-list writer when something is wrong (app.web.server: build, verify, correct, rebuild, keep the best).
"""
from __future__ import annotations

import io
import json
import math
import re
from pathlib import Path

import numpy as np

AXES = {"x": "+x", "y": "+y", "z": "+z"}
TOL_ABS, TOL_REL = 0.06, 0.002            # a printed value is found when within 0.06 mm (+0.2 %): mesh facets do not move vertices
NUM = re.compile(r"(?<![\d.])(\d+(?:[.,]\d+)?)")


# ------------------------------------------------------------------ what the drawing prints for the part
def printed_values(result: dict, part: dict) -> list[dict]:
    """The part's printed dimensions (from its views), parsed: kind diameter | radius | length | angle | other, value, text."""
    views = {f"P{v['page']}.v{v['no']}" for v in part.get("views", [])}
    out, seen = [], set()
    for d in (result.get("drawing_model") or {}).get("dimensions", []):
        if views and not (set(d.get("views") or []) & views):
            continue
        text = str(d.get("corrected_text") or d.get("text") or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        up = text.upper().replace(",", ".")
        nums = [float(n) for n in NUM.findall(up)]
        if not nums:
            continue
        if "°" in up or "DEG" in up:
            kind = "angle" if "X" not in up else "chamfer"
        elif "Ø" in up or "⌀" in up or up.startswith(("DIA", "D ")):
            kind = "diameter"
        elif re.search(r"(^|\s|X)R\s?\d", up):
            kind = "radius"
        elif re.search(r"\d\s*X\s*\d", up) and "°" not in up:
            kind = "other"                                                      # 12x30, M6x1 ...
        else:
            kind = "length"
        value = nums[-1] if kind in ("diameter", "radius") and re.match(r"^\d+\s*X", up) else nums[0]
        if re.match(r"^\d+\s*X\s*[ØR⌀]", up):                                   # "4X Ø8": the count is not the size
            value = nums[1] if len(nums) > 1 else nums[0]
        out.append({"text": text, "kind": kind, "value": value})
    return out


# ------------------------------------------------------------------ what the model has
def measure(tri: np.ndarray) -> dict:
    """Circles, arcs, face levels and sizes of the built mesh, in its own frame (mm)."""
    from app.cam import geom
    v = tri.reshape(-1, 3)
    size = (v.max(0) - v.min(0))
    radii, diam, centres, levels = set(), set(), {}, {}
    cyl = {}                                                                     # (axis, centre across, r, bore?) -> heights along the axis
    n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    n /= np.linalg.norm(n, axis=1, keepdims=True) + 1e-12
    for i, ax in enumerate("xyz"):
        flat = np.abs(n[:, i]) > 0.9999
        levels[ax] = sorted({round(float(c), 3) for c in tri[flat][:, :, i].ravel()})
        t, R = geom.rotate_to(tri, AXES[ax])
        zs = np.unique(np.round(t[:, :, 2].ravel(), 3))
        mids = (zs[:-1] + zs[1:]) / 2 if len(zs) > 1 else zs
        if len(mids) > 80:
            mids = mids[np.linspace(0, len(mids) - 1, 80).astype(int)]
        for z in mids:
            for lp in geom.slice_mesh(t, float(z)):
                for pr in geom.fit(lp):
                    if pr[0] != "A":
                        continue
                    r = float(np.linalg.norm(pr[1] - pr[3]))
                    if r > 0.75 * float(size.max()) or abs(geom.arc_sweep(pr)) < math.radians(20):
                        continue                                                 # a near-straight run fitted as a huge arc: not a feature
                    radii.add(round(r, 3))
                    if abs(geom.arc_sweep(pr)) > 2 * math.pi - 1e-3:
                        diam.add(round(2 * r, 3))
                    else:
                        diam.add(round(2 * r, 3))                               # a half bore is still dimensioned by its diameter
                    world = R.T @ np.array([pr[3][0], pr[3][1], z])               # back to the part's own frame
                    centres.setdefault(ax, set()).add(tuple(round(float(c), 3) for c in world))
                    across = tuple(round(float(world[j])) for j in range(3) if j != i)     # one entry per cylinder (1 mm grid)
                    key = (ax, across, round(r * 2) / 2, not pr[4])
                    cyl.setdefault(key, []).append((float(world[i]), r, tuple(float(world[j]) for j in range(3) if j != i)))
    # lengths a drawing dimensions: overall sizes, the thickness between neighbouring face levels, and heights from either end
    lengths = set(round(float(s), 3) for s in size)
    lo, hi = v.min(0), v.max(0)
    for i, ax in enumerate("xyz"):
        lv = levels[ax]
        for a in range(len(lv) - 1):
            lengths.add(round(lv[a + 1] - lv[a], 3))
        for L in lv:
            lengths.add(round(L - lo[i], 3))
            lengths.add(round(hi[i] - L, 3))
    # centre positions: distances between centres in a plane, and from centres to the faces across that plane
    spots = set()
    for ax, cs in centres.items():                                              # circles whose axis is `ax`
        k = "xyz".index(ax)
        across = [i for i in range(3) if i != k]
        cs = list({tuple(c[i] for i in across): c for c in cs}.values())[:80]    # one per position across the axis
        for a in range(len(cs)):
            for b in range(a + 1, len(cs)):
                pa, pb = [cs[a][i] for i in across], [cs[b][i] for i in across]
                spots.add(round(math.dist(pa, pb), 3))
                spots.add(round(abs(pa[0] - pb[0]), 3))
                spots.add(round(abs(pa[1] - pb[1]), 3))
        for c in cs:                                                            # centre to the part's outer faces across it
            for i in across:
                spots.add(round(abs(c[i] - lo[i]), 3))
                spots.add(round(abs(hi[i] - c[i]), 3))
    area = 0.5 * np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1)
    faces = {}
    for i, ax in enumerate("xyz"):
        flat = np.abs(n[:, i]) > 0.9999
        lv = np.round(tri[flat][:, 0, i], 2)
        acc = {}
        for L, a, s in zip(lv, area[flat], np.sign(n[flat][:, i])):
            k = (float(L), "+" if s > 0 else "-")
            acc[k] = acc.get(k, 0.0) + float(a)
        faces[ax] = [{"at": round(L - lo[i], 2), "faces": f"{ax}{s}", "area_mm2": round(a, 1)} for (L, s), a in sorted(acc.items()) if a > 1.0][:40]
    cylinders = []
    for (ax, _, _, bore), obs in sorted(cyl.items(), key=lambda kv: -kv[0][2]):
        k = "xyz".index(ax)
        others = [j for j in range(3) if j != k]
        r = float(np.median([o[1] for o in obs]))                               # the exact radius: the most common fit
        c = np.median(np.array([o[2] for o in obs]), axis=0)
        hs = [o[0] for o in obs]
        cylinders.append({"axis": ax, "diameter": round(2 * r, 3), "kind": "bore / inside arc" if bore else "outside / boss",
                          "centre": {"xyz"[j]: round(float(c[q]) - float(lo[j]), 2) for q, j in enumerate(others)},
                          "along_axis_from": round(min(hs) - float(lo[k]), 2), "along_axis_to": round(max(hs) - float(lo[k]), 2)})
    blocked = blocked_bores(tri, cylinders, lo)
    return {"size": [round(float(s), 3) for s in size], "diameters": sorted(diam), "radii": sorted(radii), "lengths": sorted(lengths),
            "positions": sorted(spots), "blocked_bores": blocked,
            "sheet": {"overall_size": {"x": round(float(size[0]), 3), "y": round(float(size[1]), 3), "z": round(float(size[2]), 3)},
                      "origin": "every position is measured from the model's minimum x, y and z",
                      "cylinders_and_arcs": cylinders[:70], "flat_faces": faces, "material_inside_bores": blocked}}


def blocked_bores(tri: np.ndarray, cylinders: list[dict], lo) -> list[dict]:
    """Material standing inside a bore (a sliver left when a boss is built after the bore, a bore that stops short): the bore's disk is
    sampled along its length; any solid found inside it is reported with where and how much."""
    from matplotlib.path import Path as MPath
    from app.cam import geom
    out = []
    bores = [c for c in cylinders if c["kind"].startswith("bore") and c["diameter"] >= 3
             and c["along_axis_to"] - c["along_axis_from"] > 1.0][:12]
    ang = np.linspace(0, 2 * np.pi, 24, endpoint=False)
    rings = np.concatenate([[[0.0, 0.0]], *[np.c_[f * np.cos(ang), f * np.sin(ang)] for f in (0.3, 0.6, 0.85)]])
    for c in bores:
        ax = c["axis"]
        k = "xyz".index(ax)
        t, R = geom.rotate_to(tri, AXES[ax])
        centre = np.zeros(3)
        for name, val in c["centre"].items():
            centre["xyz".index(name)] = val + float(lo["xyz".index(name)])
        r = c["diameter"] / 2
        wall = np.c_[np.cos(ang), np.sin(ang)] * (r + max(0.3, 0.05 * r))
        walled = []
        for h in np.linspace(c["along_axis_from"], c["along_axis_to"], 5)[1:-1]:
            centre[k] = h + float(lo[k])
            pc = R @ centre
            loops = geom.slice_mesh(t, float(pc[2]))
            hits = np.zeros(len(wall), int)
            for lp in loops:
                hits += MPath(lp).contains_points(pc[:2] + wall)
            walled.append(float(np.mean(hits % 2 == 1)))
        if not walled or max(walled) < 0.6:
            continue
        worst = (0.0, None)
        for h in np.linspace(c["along_axis_from"] + 0.3, c["along_axis_to"] - 0.3, 25):
            centre[k] = h + float(lo[k])
            pc = R @ centre                                                      # the bore centre in the slicing frame
            loops = geom.slice_mesh(t, float(pc[2]))
            if not loops:
                continue
            pts = pc[:2] + rings * r
            inside = np.zeros(len(pts), int)
            for lp in loops:                                                     # even-odd: inside material when inside an odd number
                inside += MPath(lp).contains_points(pts)
            share = float(np.mean(inside % 2 == 1))
            if share > worst[0]:
                worst = (share, round(h, 2))
        if worst[0] > 0.12:                                                    # ponytail: below 12 % is arc-fit noise where a bend meets a straight (an elbow showed 4-10 %); a real sliver is larger
            out.append({"bore_diameter": c["diameter"], "axis": ax, "centre": c["centre"], "at_along_axis": worst[1],
                        "blocked_percent": round(100 * worst[0])})
    return out


def _near(value: float, pool) -> float | None:
    tol = TOL_ABS + TOL_REL * value
    best = None
    for p in pool:
        if abs(p - value) <= tol and (best is None or abs(p - value) < abs(best - value)):
            best = p
    return best


def compare(printed: list[dict], m: dict) -> dict:
    """Which printed dimensions the model has. Angles and compound notes are not judged by measurement (the visual check covers them)."""
    found, missing, unjudged = [], [], []
    for d in printed:
        v = d["value"]
        if d["kind"] == "diameter":
            hit = _near(v, m["diameters"]) or (_near(v, m["lengths"]) if v > 0 else None)
        elif d["kind"] == "radius":
            hit = _near(v, m["radii"])
        elif d["kind"] == "length":
            hit = _near(v, m["lengths"]) or _near(v, m["positions"]) or _near(v, m["diameters"])
        else:
            unjudged.append(d["text"])
            continue
        (found if hit is not None else missing).append({**d, "model": hit})
    judged = len(found) + len(missing)
    return {"found": found, "missing": missing, "unjudged": unjudged, "score": round(len(found) / judged, 3) if judged else 1.0}


# ------------------------------------------------------------------ the AI check: dimensions mapped to features, and the shape
CHECK = """You are a senior mechanical design checker. You check a 3D CAD model against the engineering drawing it was built from.
The picture has two panels. LEFT, "1 DRAWING": the drawing (the views of this part, with its dimensions). RIGHT, "2 BUILT MODEL": the
built model rendered in top, front and side views and an isometric view (blue shading; the render's axes are the model's own x, y, z,
which need not match the drawing's view directions).
You also get the model's MEASUREMENT SHEET (exact, measured on the model: overall size; every cylinder / arc with its axis, diameter,
centre and where it starts and ends along its axis; every flat face level with its area) and the list of dimensions printed on the drawing.

Do this:
1. For EVERY printed dimension: decide which feature of the part it dimensions (look at the drawing: extension lines, leaders, the view),
   find that feature in the measurement sheet, and compare the printed value with the MEASURED value. Never estimate sizes from the
   pictures: use only the sheet. A dimension is ok when the measured value equals it within 0.05 mm. If the feature does not exist in
   the model, say so. Positions are measured between centres and faces in the sheet's coordinates (work out the differences).
2. List real SHAPE differences you can clearly see: a missing or extra feature, round vs square, hollow vs solid, a feature on the wrong
   side or in the wrong place, clearly wrong proportions. Ignore colours, shading, tessellation, view layout and hidden lines.
For every problem say how to correct the model, in words a CAD designer understands (the feature, the value, where).
Answer with JSON only:
{"dimensions": [{"text": "as printed", "feature": "what it dimensions", "expected": 0, "measured": 0 or null, "ok": true|false}],
 "differences": [{"feature": "...", "drawing": "...", "model": "...", "fix": "...", "severity": "major|minor"}]}"""


def side_by_side(left_png: bytes, right_png: bytes, height: int = 1100) -> bytes:
    """One picture (some providers take one per call): the drawing left, the model right, both scaled to one height, labelled."""
    from PIL import Image, ImageDraw
    a, b = (Image.open(io.BytesIO(x)).convert("RGB") for x in (left_png, right_png))
    a = a.resize((max(1, round(a.width * height / a.height)), height))
    b = b.resize((max(1, round(b.width * height / b.height)), height))
    out = Image.new("RGB", (a.width + b.width + 30, height + 40), "white")
    out.paste(a, (0, 40))
    out.paste(b, (a.width + 30, 40))
    d = ImageDraw.Draw(out)
    d.text((10, 10), "1 DRAWING", fill="black")
    d.text((a.width + 40, 10), "2 BUILT MODEL", fill="black")
    d.line([(a.width + 15, 0), (a.width + 15, height + 40)], fill="gray", width=3)
    buf = io.BytesIO()
    out.save(buf, "PNG")
    return buf.getvalue()


def ai_check(drawing_png: bytes, model_png: bytes, sheet: dict, printed: list[dict], llm_name=None, notes: str = "") -> dict:
    from app import config
    from app.llm import FilePart, make_client
    client = make_client(llm_name or config.WORKER_LLM_PROVIDER, reasoning_effort="medium")
    brief = {"printed_dimensions": [d["text"] for d in printed], "measurement_sheet": sheet}
    if notes:                                   # a known drawing: what each printed size means and the part's features, checked by an engineer
        brief["engineer_reading_notes"] = ("Trust these over a printed reading that contradicts them (a reading can be a misread digit); a "
                                           "feature they describe is part of the design, never an extra.\n" + notes)
    reply = client.generate_json(CHECK, [FilePart(side_by_side(drawing_png, model_png), "image/png"), json.dumps(brief)]).data
    if not isinstance(reply, dict):
        return {"dimensions": [], "differences": [], "error": "unreadable reply"}
    dims = [d for d in reply.get("dimensions") or [] if isinstance(d, dict) and d.get("text")]
    diffs = [d for d in reply.get("differences") or [] if isinstance(d, dict) and d.get("feature")]
    return {"dimensions": dims[:120], "differences": diffs[:15]}


# ------------------------------------------------------------------ one verification
def verify(stl: Path, drawing_png: bytes | None, result: dict, part: dict, llm_name=None, visual: bool = True, notes: str = "") -> dict:
    """Measure the model, then (with the drawing picture) the AI maps every printed dimension to its feature and checks it against the
    measurements, and lists shape differences. Without the AI only the measured presence check runs (a weaker hint)."""
    from app.preview import read_stl, render_views_png
    tri = read_stl(stl)
    printed = printed_values(result, part)
    m = measure(tri)
    present = compare(printed, m)
    report = {"model_size": m["size"], "printed": len(printed), "presence": present, "check": None, "sheet": m["sheet"]}
    if visual and drawing_png:
        try:
            png = Path(stl).with_suffix(".verify.png")
            render_views_png(stl, png, title="built model")
            report["check"] = ai_check(drawing_png, png.read_bytes(), m["sheet"], printed, llm_name, notes)
        except Exception as ex:                                                 # noqa: BLE001 - the measured hint still stands
            report["check"] = {"dimensions": [], "differences": [], "error": f"{type(ex).__name__}: {str(ex)[:200]}"}
    chk = report["check"] or {}
    wrong = [d for d in chk.get("dimensions", []) if d.get("ok") is False and d.get("measured") is not None]   # "could not measure" is not "wrong"
    majors = [d for d in chk.get("differences", []) if d.get("severity") == "major"]
    absent = [d for d in present["missing"] if d["kind"] in ("diameter", "radius")]   # a printed diameter / radius the model has nowhere
    for b in m.get("blocked_bores", []):                                         # measured, so always believed
        majors.append({"feature": f"Ø{b['bore_diameter']:g} bore", "severity": "major",
                       "drawing": "a clear bore", "model": f"material inside it ({b['blocked_percent']} % of its section at {b['at_along_axis']} mm "
                                                           f"along {b['axis']})",
                       "fix": "cut the bore AFTER every boss it passes through (a boss added after the bore refills it), or make it reach "
                              "its full length"})
    report["wrong"], report["majors"], report["absent"] = wrong, majors, absent
    report["issues"] = len(wrong) + len(majors) + (len(absent) if not chk.get("dimensions") else 0)
    report["ok"] = report["issues"] == 0 and (bool(chk.get("dimensions")) or not visual)
    return report


def feedback(report: dict, still: set | None = None) -> str:
    """The verification findings as a correction for the build-list writer. `still`: what was already reported in the round before and is
    still wrong: it goes first, marked, so the writer fixes it this time instead of the easy items again."""
    still = still or set()
    lines = []
    for d in sorted(report.get("wrong", []), key=lambda d: d.get("text") not in still):
        measured = d.get("measured") if d.get("measured") is not None else "nothing (the feature is missing)"
        mark = "STILL WRONG after your last correction - change the item that makes this feature. " if d.get("text") in still else ""
        if d.get("not_in_list"):
            mark += ("This feature is NOT in the build list (it was added during the build, at a guessed place): ADD it to the list as its own "
                     "item, with every size and position exactly as printed. ")
        lines.append(f"- {mark}{d.get('text')} ({d.get('feature')}): the drawing prints {d.get('expected')}, the built model measures {measured}. "
                     f"Make it exactly {d.get('expected')}.")
    for d in report.get("majors", []) + [x for x in (report.get("check") or {}).get("differences", []) if x.get("severity") != "major"]:
        lines.append(f"- {d.get('feature')}: the drawing shows {d.get('drawing')}; the model has {d.get('model')}. Fix: {d.get('fix')}")
    if not (report.get("check") or {}).get("dimensions"):
        for d in report.get("absent", []):
            lines.append(f"- The drawing prints {d['text']}, but the model has no {d['kind']} of {d['value']:g} anywhere.")
    return "\n".join(lines)


def summary(report: dict) -> str:
    chk = report.get("check") or {}
    dims = chk.get("dimensions") or []
    if dims:
        ok = sum(1 for d in dims if d.get("ok"))
        return (f"{ok} of {len(dims)} printed dimensions match the model"
                + (f"; {len(report['majors'])} shape difference(s)" if report.get("majors") else "; shape matches the drawing"))
    p = report["presence"]
    return f"{len(p['found'])} of {len(p['found']) + len(p['missing'])} printed sizes present in the model (shape not compared)"
