"""Runs INSIDE Autodesk Fusion (Scripts and Add-ins). Reads job.json beside it, builds the CAM setups and operations, generates the
toolpaths, posts the NC file and writes result.json. Every step is recorded as ok / failed so a first run shows exactly what to adjust;
a failed step never stops the later ones. Calls follow Autodesk's Basic Milling Workflow sample."""
import json
import os
import time
import traceback

import adsk.cam
import adsk.core
import adsk.fusion

try:
    import fusion_planner                                                       # beside this file in the add-in folder
except ImportError:                                                             # run from the app (tests)
    from app.integrations.fusion import fusion_planner

HERE = os.path.dirname(os.path.abspath(__file__))                            # job folder; the add-in passes the inbox folder of each job
R = {"steps": [], "strategies": [], "nc": None}


def step(name, fn):
    if os.path.exists(os.path.join(HERE, "cancel")):                           # the person cancelled: no further steps
        R["cancelled"] = True
        R["steps"].append({"step": name, "ok": False, "error": "cancelled"})
        return None
    try:
        out = fn()
        R["steps"].append({"step": name, "ok": True})
        return out
    except Exception:
        R["steps"].append({"step": name, "ok": False, "error": traceback.format_exc(limit=2)})
        return None


def setp(params, name, value, expr=True, enum=False):
    """Set one parameter by its name. Fusion builds differ on which way works (CAMParameter.value is read-only on some), so the other way
    is tried when the first raises. Enum parameters take a quoted string ('flood'). Pattern from faust-machines/fusion360-mcp-server (MIT)."""
    p = params.itemByName(name)
    if p is None:
        raise KeyError(f"no parameter {name}")
    try:
        if expr:
            p.expression = f"'{value}'" if enum else str(value)
        else:
            p.value.value = value
    except Exception:
        if expr:
            p.value.value = value
        else:
            p.expression = str(value)
    return p


def setp_any(params, names, value, **kw):
    """The first of these parameter names this Fusion has (names moved between builds)."""
    err = None
    for n in names:
        try:
            return setp(params, n, value, **kw)
        except Exception as e:
            err = e
    raise err


def get_cam(app, ui):
    """The document's CAM product. It only exists once the Manufacture workspace has been opened, and itemByProductType raises (not None) before."""
    def find():
        try:
            return app.activeDocument.products.itemByProductType("CAMProductType")
        except Exception:
            return None
    cam = find()
    if cam is None:
        ui.workspaces.itemById("CAMEnvironment").activate()
        adsk.doEvents()
        cam = find()
    if cam is None:
        raise RuntimeError("no CAM product: open the Manufacture workspace once")
    return adsk.cam.CAM.cast(cam)


def wait_for(future, seconds=300):
    """Wait for a generation future, but not forever (a runaway generation would freeze Fusion)."""
    end = time.monotonic() + seconds
    while future and not future.isGenerationCompleted:
        if time.monotonic() > end:
            raise RuntimeError(f"toolpath generation took over {seconds} s")
        time.sleep(1)
        adsk.doEvents()


LIBRARIES = ("systemlibraryroot://Samples/Milling Tools (Metric).json",          # Basic Milling sample
             "systemlibraryroot://Samples/Hole Making Tools (Metric).json")     # Hole sample: drills, spot drills, taps


def tool_libraries():
    out = []
    mgr = adsk.cam.CAMManager.get().libraryManager.toolLibraries
    for url in LIBRARIES:
        try:
            lib = mgr.toolLibraryAtURL(adsk.core.URL.create(url))              # None when this Fusion has no such library
            if lib:
                out.append(lib)
        except Exception:
            pass
    R["tool_libraries"] = len(out)
    return out


def _param(tool, name):
    try:
        return tool.parameters.itemByName(name).value.value
    except Exception:
        return None


def find_tool(libs, t):
    """The tool chosen from Fusion's own library (t["ref"]: library + index) when there is one; else the library tool of this type family
    and diameter (and pitch for a tap), from Autodesk's sample libraries; else a tool made from our own data (the database fallback).
    Type names differ between libraries ('tap right hand', 'tap'), so the first word of the type is matched."""
    if t.get("ref"):
        lib = adsk.cam.CAMManager.get().libraryManager.toolLibraries.toolLibraryAtURL(adsk.core.URL.create(t["ref"]["library"]))
        if lib is None or not 0 <= int(t["ref"]["index"]) < lib.count:
            raise RuntimeError(f"the chosen Fusion tool {t['name']!r} is no longer in {t['ref']['library']}")
        tool = lib.item(int(t["ref"]["index"]))
        d = (_param(tool, "tool_diameter") or 0) * 10
        if t.get("diameter") and abs(d - t["diameter"]) > 0.01:
            raise RuntimeError(f"the Fusion tool at {t['ref']['library']} #{t['ref']['index']} is now D{d:g}, not D{t['diameter']:g}: the library changed")
        return tool
    family = t["type"].split()[0]
    for lib in libs:
        for tool in lib:
            ty = str(_param(tool, "tool_type") or "")
            d = (_param(tool, "tool_diameter") or 0) * 10                       # library units are cm
            if not (ty.startswith(family) and t["diameter"] and abs(d - t["diameter"]) < 0.01):
                continue
            pitch = _param(tool, "tool_threadPitch")
            if t.get("pitch") and pitch and abs(pitch * 10 - t["pitch"]) > 0.01:
                continue
            return tool
    geo = {"DC": t["diameter"], "NOF": t["flutes"] or 2, "LCF": t["flute_length"], "OAL": t["overall_length"], "RE": t["corner_radius"]}
    if t.get("pitch"):
        geo["TP"] = t["pitch"]                                                  # thread pitch (taps)
    if t["type"].startswith("turning"):
        geo = {"RE": t["corner_radius"]}                                        # a turning insert: its nose radius; Fusion fills the rest
    data = {"type": t["type"], "unit": "millimeters", "description": t["name"], "post-process": {"number": t["number"]},
            "geometry": {k: v for k, v in geo.items() if v is not None}}
    return adsk.cam.Tool.createFromJson(json.dumps(data))


AXES = {"x": (1, 0, 0), "y": (0, 1, 0), "z": (0, 0, 1)}


def _along(a, axis):
    return abs(abs(a.x * axis[0] + a.y * axis[1] + a.z * axis[2]) - 1) < 1e-6


def compare_import(expect, extents_mm, volume_mm3):
    """Problems between what SolidWorks recorded and what Fusion imported (empty = same part). Sizes are compared sorted, so a part that
    Fusion stands up differently (Y-up / Z-up) still matches; a figure missing from the record is not checked."""
    out = []
    bb = expect.get("bbox_mm")
    if bb:
        want = sorted(abs(bb[1][i] - bb[0][i]) for i in range(3))
        got = sorted(extents_mm)
        if any(abs(w - g) > 0.1 + 0.0005 * w for w, g in zip(want, got)):
            out.append("size: SolidWorks " + " x ".join(f"{v:.2f}" for v in want) + " mm, Fusion " + " x ".join(f"{v:.2f}" for v in got) + " mm (sorted)")
    v = expect.get("volume_mm3")
    if v and abs(volume_mm3 - v) > 0.005 * v:
        out.append(f"volume: SolidWorks {v:.0f} mm3, Fusion {volume_mm3:.0f} mm3")
    return out


def hole_faces(body, diameter, up):
    """Faces of the holes this operation machines (diameter None = every hole). Autodesk's hole recognition first (needs the Manufacturing
    Extension: the sample's call, segments top to bottom, lengths in cm); the plain cylinder match when recognition is not available."""
    axis = AXES[up[1]]
    try:
        inp = adsk.cam.RecognizedHolesInput.create()
        groups = adsk.cam.RecognizedHoleGroup.recognizeHoleGroupsWithInput([body], inp)
        out, seen = [], set()
        for gi in range(groups.count):
            group = groups.item(gi)
            for hi in range(group.count):
                hole = group.item(hi)
                for si in range(hole.segmentCount):
                    seg = hole.segment(si)
                    if seg.holeSegmentType != adsk.cam.HoleSegmentType.HoleSegmentTypeCylinder or not _along(seg.axis, axis):
                        continue
                    if diameter is not None and abs(seg.topDiameter * 10 - diameter) > 0.05:
                        continue
                    for f in seg.faces:
                        if f.tempId not in seen:
                            seen.add(f.tempId)
                            out.append(f)
        R["holes_recognized"] = R.get("holes_recognized", 0) + len(out)
        return out
    except Exception:
        R["holes_note"] = "hole recognition not available (Manufacturing Extension?): holes matched by cylinder diameter"
    out = []
    for f in body.faces:
        g = f.geometry
        if g.objectType == adsk.core.Cylinder.classType() and (diameter is None or abs(2 * g.radius * 10 - diameter) < 0.05) and _along(g.axis, axis):
            out.append(f)
    return out


def pocket_bottoms(body, up):
    """Bottom faces of the blind pockets seen from the setup's top (Autodesk's pocket recognition; through pockets have no bottom face)."""
    axis = AXES[up[1]]
    sign = 1 if up[0] == "+" else -1
    look = adsk.core.Vector3D.create(-sign * axis[0], -sign * axis[1], -sign * axis[2])           # looking down from the top
    pockets = adsk.cam.RecognizedPocket.recognizePockets(body, look)
    faces = []
    for i in range(pockets.count):
        pk = pockets.item(i)
        if pk.isThrough:
            continue
        for f in pk.faces:
            r = f.evaluator.getNormalAtPoint(f.pointOnFace)
            n = r[1] if isinstance(r, tuple) else r
            if n.isParallelTo(look):                                                  # the floor, not the walls
                faces.append(f)
    R["pockets_recognized"] = R.get("pockets_recognized", 0) + int(pockets.count)
    return faces


def select_pockets(op, faces):
    """Give a 2D pocket operation the recognised floors as its geometry (the sample's PocketSelection on the 'pockets' parameter)."""
    pv = op.parameters.itemByName("pockets").value
    chains = pv.getCurveSelections()
    sel = chains.createNewPocketSelection()
    sel.inputGeometry = faces
    pv.applyCurveSelections(chains)


def set_choice(params, name, values):
    """An enum parameter: the first of these values this Fusion accepts (ids differ between builds)."""
    err = None
    for v in values:
        try:
            return setp(params, name, v, enum=True)
        except Exception as e:
            err = e
    raise RuntimeError(f"{name}: none of {values} accepted ({err})")


def select_silhouette(op, body):
    """A 2D contour's geometry: the part's outline seen from the setup's top (a silhouette selection), so the walls are what is finished."""
    pv = op.parameters.itemByName("contours").value
    chains = pv.getCurveSelections()
    sel = chains.createNewSilhouetteSelection()
    sel.inputGeometry = [body]
    sel.loopType = adsk.cam.LoopTypes.OnlyOutsideLoops
    sel.sideType = adsk.cam.SideTypes.AlwaysOutsideSideType
    pv.applyCurveSelections(chains)


def face_up(body, up):
    """The biggest planar face whose outward normal points `up` (+z, -x, ...): the top of the part on that side, used as the WCS Z axis."""
    axis = AXES[up[1]]
    sign = 1 if up[0] == "+" else -1
    want = adsk.core.Vector3D.create(sign * axis[0], sign * axis[1], sign * axis[2])
    best = None
    for f in body.faces:
        if f.geometry.objectType != adsk.core.Plane.classType():
            continue
        r = f.evaluator.getNormalAtPoint(f.pointOnFace)
        n = r[1] if isinstance(r, tuple) else r
        if n.isParallelTo(want) and n.dotProduct(want) > 0 and (best is None or f.area > best.area):
            best = f
    if best is None:
        raise RuntimeError(f"no flat face points {up}: set this setup's WCS by hand")
    return best


def _edge_dir(e):
    g = e.geometry
    return adsk.core.Vector3D.create(g.endPoint.x - g.startPoint.x, g.endPoint.y - g.startPoint.y, g.endPoint.z - g.startPoint.z)


def orient(su, body, up):
    """Turn the setup's WCS so Z points `up`: the documented way is mode 'axesXY' with an X and a Y axis (edges), Z = X x Y. Two
    perpendicular straight edges of the face that points up are taken, in the order whose cross product points up."""
    pr = su.parameters
    top = face_up(body, up)
    r = top.evaluator.getNormalAtPoint(top.pointOnFace)
    n = r[1] if isinstance(r, tuple) else r
    lines = [e for e in top.edges if e.geometry.objectType == adsk.core.Line3D.classType()]
    pair = next(((a, b) for i, a in enumerate(lines) for b in lines[i + 1:] if abs(_edge_dir(a).dotProduct(_edge_dir(b))) < 1e-6), None)
    if pair is None:
        raise RuntimeError(f"the face that points {up} has no two square straight edges: set this setup's WCS by hand")
    x, y = pair
    if _edge_dir(x).crossProduct(_edge_dir(y)).dotProduct(n) < 0:
        x, y = y, x                                                             # X x Y must point up
    setp(pr, "wcs_orientation_mode", "axesXY", enum=True)
    pr.itemByName("wcs_orientation_axisX").value.value = [x]
    pr.itemByName("wcs_orientation_axisY").value.value = [y]


def op_messages(op):
    """What Fusion says about one operation after generating it (warnings such as a tool too short or a collision, and errors)."""
    out = []
    for flag, text in (("hasWarning", "warning"), ("hasError", "error")):
        try:
            if getattr(op, flag):
                out.append({"op": str(op.name), "level": text, "text": str(getattr(op, text))[:500]})
        except Exception:
            pass
    return out


def _dir(v):
    """The model direction a vector points along: '+z', '-x', ..."""
    c = (v.x, v.y, v.z)
    i = max(range(3), key=lambda k: abs(c[k]))
    return ("+" if c[i] > 0 else "-") + "xyz"[i]


def read_features(body):
    """What the plan needs from the part, read from Fusion's model (mm): its size, its holes (Autodesk's hole recognition: diameter,
    the side it opens to, depth, through or blind, threaded, counterbored), the smallest inside corner radius, and whether it is turned."""
    bx = body.boundingBox
    size = [abs(bx.maxPoint.x - bx.minPoint.x) * 10, abs(bx.maxPoint.y - bx.minPoint.y) * 10, abs(bx.maxPoint.z - bx.minPoint.z) * 10]
    holes, note = [], None
    try:
        groups = adsk.cam.RecognizedHoleGroup.recognizeHoleGroupsWithInput([body], adsk.cam.RecognizedHolesInput.create())
        for gi in range(groups.count):
            group = groups.item(gi)
            for hi in range(group.count):
                hole = group.item(hi)
                segs = [hole.segment(i) for i in range(hole.segmentCount)]
                cyl = [g for g in segs if g.holeSegmentType == adsk.cam.HoleSegmentType.HoleSegmentTypeCylinder]
                if not cyl:
                    continue
                main = cyl[-1]                                                  # the deepest bore; wider ones above are counterbores
                d = float(main.topDiameter) * 10
                holes.append({"d": round(d, 3), "up": _dir(hole.axis), "depth": round(float(hole.totalLength) * 10, 3),
                              "through": bool(hole.isThrough), "threaded": bool(hole.isThreaded),
                              "counterbore": any(float(g.topDiameter) * 10 > d + 0.05 for g in cyl)})
    except Exception:
        note = "hole recognition not available (Manufacturing Extension?): no holes planned"
    radii, axes, turned_ok = [], set(), True
    thin = min(range(3), key=lambda i: size[i])
    hole_r = {round(h["d"] / 2, 2) for h in holes}
    for f in body.faces:
        g = f.geometry
        kind = g.objectType
        if kind == adsk.core.Plane.classType():
            r = f.evaluator.getNormalAtPoint(f.pointOnFace)
            n = r[1] if isinstance(r, tuple) else r
            axes.add(("n", _dir(n)[1]))
            continue
        if kind in (adsk.core.Cylinder.classType(), adsk.core.Cone.classType(), adsk.core.Torus.classType()):
            axes.add(("a", _dir(g.axis)[1]))
            if kind == adsk.core.Cylinder.classType():
                r = round(float(g.radius) * 10, 3)
                if _dir(g.axis)[1] == "xyz"[thin] and round(r, 2) not in hole_r:
                    radii.append(r)
        else:
            turned_ok = False                                                   # a free-form face: not a turned part
    turned = None
    letters = {a for _, a in axes}
    if turned_ok and len(letters) == 1 and any(k == "a" for k, _ in axes):
        k = "xyz".index(letters.pop())
        others = [size[i] for i in range(3) if i != k]
        if abs(others[0] - others[1]) < 0.1:
            turned = {"axis": "xyz"[k], "length": round(size[k], 3), "max_diameter": round(others[0], 3), "bore_diameter_min": None}
    return {"size": [round(v, 3) for v in size], "holes": holes, "inside_corner_min_radius": min(radii) if radii else None,
            "turned": turned, "note": note}


def plan_here(job, body):
    """Plan mode: read the part, plan with fusion_planner, and turn the plan into the operations this script builds."""
    inp = job["inputs"]
    features = read_features(body)
    R["features"] = {k: features[k] for k in ("size", "inside_corner_min_radius", "turned", "note")} | {"holes": len(features["holes"])}
    plan = fusion_planner.plan(features, inp["material"], inp["machine"], inp["tools"], inp["cutting"], inp.get("chosen"))
    if features.get("note"):
        plan["warnings"].append(features["note"])
    R["plan"] = plan
    job.update(fusion_planner.to_fusion(plan, {t["id"]: t for t in inp["tools"]}))
    job["post"]["capability"] = "turning" if job["process"] == "turning" else "milling"


def post_program(app, cam, ops, folder, filename, display_name, turning, vendor="Autodesk", match="fanuc"):
    """Post these operations with Autodesk's generic post for the process (Fusion's post library); returns the NC file's path."""
    q = adsk.cam.CAMManager.get().libraryManager.postLibrary.createQuery(adsk.cam.LibraryLocations.Fusion360LibraryLocation)
    q.vendor = vendor
    q.capability = adsk.cam.PostCapabilities.Turning if turning else adsk.cam.PostCapabilities.Milling
    posts = list(q.execute())
    post = next((c for c in posts if match in c.description.lower()), posts[0] if posts else None)
    if post is None:
        raise RuntimeError(f"no {vendor} {'turning' if turning else 'milling'} post found")
    ni = cam.ncPrograms.createInput()
    ni.displayName = display_name
    pr = ni.parameters
    setp(pr, "nc_program_filename", filename, expr=False)
    setp(pr, "nc_program_nc_extension", post.extension, expr=False)
    setp(pr, "nc_program_output_folder", folder.replace("\\", "/"), expr=False)
    setp(pr, "nc_program_openInEditor", False, expr=False)
    ni.operations = ops
    prog = cam.ncPrograms.add(ni)
    prog.postConfiguration = post
    prog.postProcess(adsk.cam.NCProgramPostProcessOptions.create())
    while app.hasActiveJobs:
        time.sleep(2)
        adsk.doEvents()
    return os.path.join(folder, filename + post.extension)


def gather_catalog(cam):
    """What this Fusion offers for the recommendation: its machines, its tool libraries (tool types with their diameters) and the
    document's stock materials. Each part that this Fusion cannot list is reported, the rest still gathered."""
    try:
        import fusion_tools as ft
    except ImportError:
        from app.integrations.fusion import fusion_tools as ft
    out, notes = {"machines": [], "tool_libraries": [], "materials": []}, []
    try:
        out["machines"] = ft.get_available_machines()["machines"]
    except Exception as ex:
        notes.append(f"machines not listed: {ex}")
    for m in out["machines"]:                                                   # id, post, simulation model (what Fusion's API says)
        try:
            m.update({k: v for k, v in ft.get_machine_details(m["url"]).items() if k not in m})
        except Exception as ex:
            notes.append(f"machine {m.get('model')} details not read: {ex}")
    out["tools"] = []
    for url, lib in ft._libraries(every=True):
        types = {}
        try:
            for i in range(lib.count):
                info = ft._tool_info(lib.item(i), url, i, full=True)
                types.setdefault(str(info["type"]), set()).add(info["diameter_mm"])
                if len(out["tools"]) < 600:                                     # every tool, each with its library + index
                    out["tools"].append(info)
            out["tool_libraries"].append({"url": url, "tools": lib.count, "types": {k: sorted(v) for k, v in types.items()}})
        except Exception as ex:
            notes.append(f"tool library {url} not read: {ex}")
    try:
        lib = cam.documentStockMaterialLibrary
        out["materials"] = [lib.item(i).name for i in range(lib.count)]
    except Exception as ex:
        notes.append(f"stock materials not listed: {ex}")
    out["notes"] = notes
    return out


def find_document(app, job_name):
    for i in range(app.documents.count):
        d = app.documents.item(i)
        try:
            a = d.attributes.itemByName("TealCam", "job")
            if a and a.value == job_name:
                d.activate()
                return d
        except Exception:
            pass
    return None


def run(context):
    run_job(HERE)


def run_job(folder, quiet=False):
    """Build, generate and post the job in `folder` (job.json + the STEP); result.json and the NC file are written there."""
    global HERE
    HERE = folder
    R.clear()
    R.update(steps=[], strategies=[], nc=None)
    app = adsk.core.Application.get()
    ui = app.userInterface
    job = json.load(open(os.path.join(HERE, "job.json"), encoding="utf-8"))
    reused = find_document(app, job["reuse"]) if job.get("reuse") else None
    if reused:
        R["steps"].append({"step": f"reuse the analysed document ({job['reuse']})", "ok": True})
    else:
        step("import the STEP", lambda: app.importManager.importToNewDocument(
            app.importManager.createSTEPImportOptions(os.path.join(HERE, job["model"]))))
    cam = get_cam(app, ui)
    step("tag the document with the job", lambda: app.activeDocument.attributes.add("TealCam", "job", os.path.basename(HERE)))   # the MCP tools find it by this
    body = cam.designRootOccurrence.bRepBodies.item(0)
    bx = body.boundingBox                                                       # cm
    problems = compare_import(job.get("expect") or {}, [abs(bx.maxPoint.x - bx.minPoint.x) * 10, abs(bx.maxPoint.y - bx.minPoint.y) * 10,
                                                        abs(bx.maxPoint.z - bx.minPoint.z) * 10], float(body.volume) * 1000)
    if problems:                                                                # not the part SolidWorks made: no toolpaths on it
        R["steps"].append({"step": "check the import against SolidWorks", "ok": False, "error": "; ".join(problems)})
        R["stopped"] = "the imported part differs from the SolidWorks part: " + "; ".join(problems)
        json.dump(R, open(os.path.join(HERE, "result.json"), "w", encoding="utf-8"), indent=1)
        if not quiet:
            ui.messageBox("Stopped: " + R["stopped"])
        return
    R["steps"].append({"step": "check the import against SolidWorks", "ok": True})
    if job.get("mode") == "analyse":                                            # read the part and what this Fusion offers, then stop
        R["features"] = step("read the part's features", lambda: read_features(body))
        R["catalog"] = step("list Fusion's machines, tools and materials", lambda: gather_catalog(cam))
        json.dump(R, open(os.path.join(HERE, "result.json"), "w", encoding="utf-8"), indent=1, default=str)
        if not quiet:
            ui.messageBox("Analysed: the recommendation is in the app.")
        return
    if job.get("mode") == "plan":                                               # Fusion makes the plan itself
        step("plan the machining (material, tools, setups, speeds)", lambda: plan_here(job, body))
        if not job.get("ops"):
            R["stopped"] = "no plan: " + next((x.get("error", "").strip().split("\n")[-1] for x in R["steps"] if not x["ok"]), "nothing to machine")
            json.dump(R, open(os.path.join(HERE, "result.json"), "w", encoding="utf-8"), indent=1)
            if not quiet:
                ui.messageBox("Stopped: " + R["stopped"])
            return
    lib = tool_libraries()
    ops_made, setups = [], {}
    turning = job.get("process") == "turning"
    for item in job.get("skipped", []):                                         # operations with no Fusion equivalent: reported, never dropped quietly
        R["steps"].append({"step": f"operation: {item['title']}", "ok": False, "error": f"not sent to Fusion: {item['why']}"})
    R["skipped"] = job.get("skipped", [])
    for s in job["setups"]:
        def make_setup(s=s):
            si = cam.setups.createInput(adsk.cam.OperationTypes.TurningOperation if turning else adsk.cam.OperationTypes.MillingOperation)
            si.models = [body]
            box = (job.get("inputs") or {}).get("stock_box") if not turning else None   # L x W x H the person confirmed (mm)
            si.stockMode = adsk.cam.SetupStockModes.RelativeCylinderStock if turning else \
                adsk.cam.SetupStockModes.FixedBoxStock if box else adsk.cam.SetupStockModes.RelativeBoxStock
            su = cam.setups.add(si)
            su.name = s["title"]
            pr = su.parameters
            st = job["stock"]
            step("stock offsets: simple", lambda: setp(pr, "job_stockOffsetMode", "simple", enum=True))           # documented
            step("stock offset sides", lambda: setp_any(pr, ("job_stockOffsetSides", "job_stockOffset"), f"{st['side']} mm"))
            if box:                                                             # parameter names unverified until a real Fusion run
                for axis, v in zip("XYZ", box):
                    step(f"stock box {axis} {v:g} mm", lambda axis=axis, v=v: setp(pr, f"job_stockFixed{axis}", f"{v} mm"))
            elif not turning:
                step("stock offset top", lambda: setp(pr, "job_stockOffsetTop", f"{st['top']} mm"))
                step("stock offset bottom", lambda: setp(pr, "job_stockOffsetBottom", f"{st['bottom']} mm"))
            if s["up"] != "+z" or turning:                                      # Z along the side that points up / along the spindle
                step(f"setup {s['id']}: WCS Z axis {s['up']}", lambda: orient(su, body, s["up"]))
            step(f"setup {s['id']}: WCS origin mode", lambda: set_choice(pr, "wcs_origin_mode", ["modelPoint", "stockPoint"]))
            step(f"setup {s['id']}: WCS origin {job['wcs_box_point']}", lambda: setp(pr, "wcs_origin_boxPoint", job["wcs_box_point"], expr=False))
            return su
        setups[s["id"]] = step(f"setup {s['id']}: {s['title']}", make_setup)
        inp = job.get("inputs") or {}
        su = setups[s["id"]]
        if su and inp.get("fusion_machine_url"):
            step(f"setup {s['id']}: machine", lambda: setattr(su, "machine", adsk.cam.CAMManager.get().libraryManager.machineLibrary.machineAtURL(
                adsk.core.URL.create(inp["fusion_machine_url"]))))
        if su and inp.get("stock_material"):
            def stock_material(su=su):
                lib = cam.documentStockMaterialLibrary
                m = next((lib.item(i) for i in range(lib.count) if lib.item(i).name == inp["stock_material"]), None)
                if m is None:
                    raise RuntimeError(f"no stock material {inp['stock_material']!r} in this document")
                su.stockMaterial = m
            step(f"setup {s['id']}: stock material", stock_material)
    for o in job["ops"]:
        su = setups.get(o["setup"])
        if not su:
            R["steps"].append({"step": f"operation: {o['title']}", "ok": False, "error": f"setup {o['setup']} was not made"})
            continue

        def make_op(o=o, su=su):
            ok = [n for n in o["strategies"] if n in list(su.operations.compatibleStrategies)] if hasattr(su.operations, "compatibleStrategies") else o["strategies"]
            if not ok:
                raise RuntimeError(f"none of {o['strategies']} is available (license / extension?)")
            oi = su.operations.createInput(ok[0])
            oi.tool = find_tool(lib, o["tool"])
            oi.displayName = o["title"]
            op = su.operations.add(oi)
            pr = op.parameters
            if o.get("rpm"):
                step(f"{o['title']}: spindle speed", lambda: setp(pr, "tool_spindleSpeed", o["rpm"]))
            if o.get("feed"):
                step(f"{o['title']}: cutting feed", lambda: setp(pr, "tool_feedCutting", o["feed"]))
            if o.get("coolant"):
                step(f"{o['title']}: coolant", lambda: setp(pr, "tool_coolant", o["coolant"], enum=True))
            if o.get("cycles"):                                                 # drilling / peck / tapping / bore milling
                step(f"{o['title']}: cycle {o['cycles'][0]}", lambda: set_choice(pr, "cycleType", o["cycles"]))
            if o.get("peck_mm"):
                step(f"{o['title']}: peck {o['peck_mm']:g} mm", lambda: setp_any(pr, ("incrementalDepth", "pecking_depth"), f"{o['peck_mm']} mm"))
            up = next(s["up"] for s in job["setups"] if s["id"] == o["setup"])
            if o["kind"] == "rough" and pr.itemByName("pockets") is not None:  # a 2D strategy: machine the recognised pockets
                floors = pocket_bottoms(body, up)
                if floors:
                    step(f"{o['title']}: recognised pockets", lambda: select_pockets(op, floors))
            if o.get("geometry") == "silhouette":
                if pr.itemByName("contours") is None:
                    raise RuntimeError(f"strategy {ok[0]} takes no contour: its geometry would be Fusion's default")
                step(f"{o['title']}: the part's outline", lambda: select_silhouette(op, body))
            if o.get("hole_diameter") or o["kind"] == "spot":
                faces = hole_faces(body, o.get("hole_diameter"), up)
                if not faces:
                    raise RuntimeError(f"no hole of D{o['hole_diameter']:g} found in the model" if o.get("hole_diameter") else "no hole found in the model")
                step(f"{o['title']}: hole mode", lambda: setp(pr, "holeMode", "selectedFaces", enum=True))
                pr.itemByName("holeFaces").value.value = faces                    # documented (Hole sample)
            return op
        op = step(f"operation: {o['title']}", make_op)
        if op:
            ops_made.append(op)
    R["strategies"] = sorted({n for su in setups.values() if su for n in su.operations.compatibleStrategies}) if setups else []
    fut = step("generate toolpaths", lambda: cam.generateToolpath(ops_made))
    step("wait for toolpaths", lambda: wait_for(fut))                            # without this wait the post hangs Fusion in an "active job" state
    R["bad_ops"] = [str(o.name) for o in ops_made if not o.isToolpathValid]
    R["op_messages"] = [m for o in ops_made for m in op_messages(o)]             # Fusion's own warnings: tool reach, collisions, gouges
    def post_it():
        R["nc"] = post_program(app, cam, ops_made, HERE, job["post"]["filename"], job["part"], turning, job["post"]["vendor"], job["post"]["match"])
    step("post the NC file", post_it)
    json.dump(R, open(os.path.join(HERE, "result.json"), "w", encoding="utf-8"), indent=1)
    failed = [x["step"] for x in R["steps"] if not x["ok"]]
    if quiet:
        return
    ui.messageBox("Done." if not failed else f"{len(failed)} step(s) failed; see result.json:\n" + "\n".join(failed[:8]))
