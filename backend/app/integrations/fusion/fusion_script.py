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

HERE = os.path.dirname(os.path.abspath(__file__))                            # job folder; the add-in passes the inbox folder of each job
R = {"steps": [], "strategies": [], "nc": None}


def step(name, fn):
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


def find_tool(lib, t):
    """The library tool of this type and diameter (the sample's way), else a tool made from our own data."""
    for tool in lib:
        ty = tool.parameters.itemByName("tool_type").value.value
        d = tool.parameters.itemByName("tool_diameter").value.value * 10          # library units are cm
        if ty == t["type"] and t["diameter"] and abs(d - t["diameter"]) < 0.01:
            return tool
    data = {"type": t["type"], "unit": "millimeters", "description": t["name"], "post-process": {"number": t["number"]},
            "geometry": {"DC": t["diameter"], "NOF": t["flutes"] or 2, "LCF": t["flute_length"], "OAL": t["overall_length"], "RE": t["corner_radius"]}}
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


def run(context):
    run_job(HERE)


def run_job(folder, quiet=False):
    """Build, generate and post the job in `folder` (job.json + the STEP); result.json and the NC file are written there."""
    global HERE
    HERE = folder
    R.update(steps=[], strategies=[], nc=None)
    app = adsk.core.Application.get()
    ui = app.userInterface
    job = json.load(open(os.path.join(HERE, "job.json"), encoding="utf-8"))
    step("import the STEP", lambda: app.importManager.importToNewDocument(
        app.importManager.createSTEPImportOptions(os.path.join(HERE, job["model"]))))
    cam = get_cam(app, ui)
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
    lib = adsk.cam.CAMManager.get().libraryManager.toolLibraries.toolLibraryAtURL(
        adsk.core.URL.create("systemlibraryroot://Samples/Milling Tools (Metric).json"))
    ops_made, setups = [], {}
    for s in job["setups"]:
        def make_setup(s=s):
            si = cam.setups.createInput(adsk.cam.OperationTypes.MillingOperation)
            si.models = [body]
            su = cam.setups.add(si)
            su.name = s["title"]
            su.stockMode = adsk.cam.SetupStockModes.RelativeBoxStock
            pr = su.parameters
            st = job["stock"]
            step("stock mode", lambda: setp(pr, "job_stockMode", "default", enum=True))          # 'default' = relative size box (verified on Fusion 2705)
            step("stock offset sides", lambda: setp_any(pr, ("job_stockOffset", "job_stockOffsetSides"), f"{st['side']} mm"))
            step("stock offset top", lambda: setp(pr, "job_stockOffsetTop", f"{st['top']} mm"))
            step("stock offset bottom", lambda: setp(pr, "job_stockOffsetBottom", f"{st['bottom']} mm"))
            setp(pr, "wcs_origin_mode", "modelPoint")
            setp(pr, "wcs_origin_boxPoint", job["wcs_box_point"])
            return su
        setups[s["id"]] = step(f"setup {s['id']}: {s['title']}", make_setup)
        if s["up"] != "+z":                                                       # needs the WCS turned: Fusion's orientation parameters differ by version
            R["steps"].append({"step": f"setup {s['id']} orientation ({s['up']} up)", "ok": False,
                               "error": "not set by this script yet: turn the WCS in Fusion (Setup > WCS > Orientation) to the face that points up"})
    for o in job["ops"]:
        su = setups.get(o["setup"])
        if not su:
            continue

        def make_op(o=o, su=su):
            ok = [n for n in o["strategies"] if n in list(su.operations.compatibleStrategies)] if hasattr(su.operations, "compatibleStrategies") else o["strategies"]
            if not ok:
                raise RuntimeError(f"none of {o['strategies']} is available (license / extension?)")
            oi = su.operations.createInput(ok[0])
            oi.tool = find_tool(lib, o["tool"])
            oi.displayName = o["title"]
            op = su.operations.add(oi)
            if o.get("rpm"):
                step(f"{o['title']}: spindle speed", lambda: setp(op.parameters, "tool_spindleSpeed", o["rpm"]))
            if o.get("feed"):
                step(f"{o['title']}: cutting feed", lambda: setp(op.parameters, "tool_feedCutting", o["feed"]))
            if o.get("coolant"):
                step(f"{o['title']}: coolant", lambda: setp(op.parameters, "tool_coolant", o["coolant"], enum=True))
            up = next(s["up"] for s in job["setups"] if s["id"] == o["setup"])
            if o["kind"] == "rough" and op.parameters.itemByName("pockets") is not None:      # a 2D strategy: machine the recognised pockets
                floors = pocket_bottoms(body, up)
                if floors:
                    step(f"{o['title']}: recognised pockets", lambda: select_pockets(op, floors))
            if o.get("hole_diameter") or o["kind"] == "spot":
                faces = hole_faces(body, o.get("hole_diameter"), up)
                if not faces:
                    raise RuntimeError(f"no hole of D{o['hole_diameter']:g} found in the model" if o.get("hole_diameter") else "no hole found in the model")
                setp(op.parameters, "holeMode", "selectedFaces")
                op.parameters.itemByName("holeFaces").value.value = faces
            return op
        op = step(f"operation: {o['title']}", make_op)
        if op:
            ops_made.append(op)
    R["strategies"] = sorted({n for su in setups.values() if su for n in su.operations.compatibleStrategies}) if setups else []
    fut = step("generate toolpaths", lambda: cam.generateToolpath(ops_made))
    step("wait for toolpaths", lambda: wait_for(fut))                            # without this wait the post hangs Fusion in an "active job" state
    R["bad_ops"] = [o.name for o in ops_made if not o.isToolpathValid]
    q = adsk.cam.CAMManager.get().libraryManager.postLibrary.createQuery(adsk.cam.LibraryLocations.Fusion360LibraryLocation)
    q.vendor = job["post"]["vendor"]
    q.capability = adsk.cam.PostCapabilities.Milling
    posts = list(q.execute())
    post = next((c for c in posts if job["post"]["match"] in c.description.lower()), posts[0] if posts else None)
    if post:
        def post_it():
            ni = cam.ncPrograms.createInput()
            ni.displayName = job["part"]
            pr = ni.parameters
            setp(pr, "nc_program_filename", job["post"]["filename"], expr=False)
            setp(pr, "nc_program_nc_extension", post.extension, expr=False)
            setp(pr, "nc_program_output_folder", HERE.replace("\\", "/"), expr=False)
            setp(pr, "nc_program_openInEditor", False, expr=False)
            ni.operations = ops_made
            prog = cam.ncPrograms.add(ni)
            prog.postConfiguration = post
            prog.postProcess(adsk.cam.NCProgramPostProcessOptions.create())
            while app.hasActiveJobs:
                time.sleep(2)
                adsk.doEvents()
            R["nc"] = os.path.join(HERE, job["post"]["filename"] + post.extension)
        step("post the NC file", post_it)
    else:
        R["steps"].append({"step": "choose a post", "ok": False, "error": "no Autodesk milling post found"})
    json.dump(R, open(os.path.join(HERE, "result.json"), "w", encoding="utf-8"), indent=1)
    failed = [x["step"] for x in R["steps"] if not x["ok"]]
    if quiet:
        return
    ui.messageBox("Done." if not failed else f"{len(failed)} step(s) failed; see result.json:\n" + "\n".join(failed[:8]))
