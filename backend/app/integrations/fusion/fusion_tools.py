"""The CAM tools the Fusion MCP server offers, run INSIDE Fusion on its main thread (the add-in's bridge calls call()). Each tool works on
one job's document: the document a Plan in Fusion job imported (tagged TealCam/job = the job's folder name). Names and API calls are
Autodesk's documented CAM API where it has one (see fusion_script.py); undocumented parameter names fail with Fusion's own message.

Every tool returns a plain dict (JSON); a problem raises, and the bridge returns it as {"error": ...}."""
import adsk.cam
import adsk.core

try:
    import fusion_script as fs                                                  # beside this file in the add-in folder
except ImportError:
    from app.integrations.fusion import fusion_script as fs

TAG = ("TealCam", "job")
PARAMS = ("tool_spindleSpeed", "tool_feedCutting", "tool_feedPlunge", "tool_coolant", "maximumStepdown", "optimalLoad", "stepover",
          "cycleType", "incrementalDepth", "stockToLeave", "finishingStockToLeave")
_LOCATIONS = ("LocalLibraryLocation", "CloudLibraryLocation", "Fusion360LibraryLocation", "HubLibraryLocation")


# ------------------------------------------------------------------ finding things
def _app():
    return adsk.core.Application.get()


def _doc(job):
    for i in range(_app().documents.count):
        d = _app().documents.item(i)
        a = d.attributes.itemByName(*TAG)
        if a and a.value == job:
            d.activate()
            return d
    raise ValueError(f"no open Fusion document for job {job!r}: list_jobs shows the open ones")


def _cam(job):
    _doc(job)
    return fs.get_cam(_app(), _app().userInterface)


def _setup(cam, name):
    for i in range(cam.setups.count):
        s = cam.setups.item(i)
        if s.name == name:
            return s
    raise ValueError(f"no setup {name!r}: " + ", ".join(cam.setups.item(i).name for i in range(cam.setups.count)))


def _operation(setup, name):
    for i in range(setup.operations.count):
        o = setup.operations.item(i)
        if o.name == name:
            return o
    raise ValueError(f"no operation {name!r} in {setup.name}: " + ", ".join(setup.operations.item(i).name for i in range(setup.operations.count)))


def _tool_info(tool, library=None, index=None, full=False):
    p = lambda n: fs._param(tool, n)
    out = {"type": p("tool_type"), "diameter_mm": round((p("tool_diameter") or 0) * 10, 3), "flute_length_mm": round((p("tool_fluteLength") or 0) * 10, 3),
           "overall_length_mm": round((p("tool_overallLength") or 0) * 10, 3), "number": p("tool_number"), "description": p("tool_description")}
    if full:                                                                    # what the recommendation and the plan need (cm -> mm)
        out.update(flutes=p("tool_numberOfFlutes"), corner_radius_mm=round((p("tool_cornerRadius") or 0) * 10, 3),
                   tool_material=p("tool_material"), pitch_mm=round((p("tool_threadPitch") or 0) * 10, 4), point_angle=p("tool_tipAngle"),
                   holder=p("holder_description") or "", presets=_presets(tool))
    if library is not None:
        out.update(library=library, index=index)
    return out


def _presets(tool):
    """The tool's cutting presets as Fusion keeps them (name, spindle speed, cutting feed): shown with the tool, never used blindly."""
    out = []
    try:
        for i in range(tool.presets.count):
            pr = tool.presets.item(i)
            q = lambda n: fs._param(pr, n)
            out.append({"name": pr.name, "rpm": q("tool_spindleSpeed"), "feed_mm_min": (q("tool_feedCutting") or 0) * 10 or None})
    except Exception:
        pass
    return out[:6]


def _libraries(library=None, every=False):
    mgr = adsk.cam.CAMManager.get().libraryManager.toolLibraries
    urls = [library] if library else list(fs.LIBRARIES)
    if every and not library:                                                   # the shop's own libraries (local, cloud, hub) as well
        for loc in _LOCATIONS:
            try:
                urls += [u.toString() for u in mgr.childAssetURLs(mgr.urlByLocation(getattr(adsk.cam.LibraryLocations, loc)))]
            except Exception:
                pass
        urls = list(dict.fromkeys(urls))
    out = []
    for url in urls:
        try:
            lib = mgr.toolLibraryAtURL(adsk.core.URL.create(url))
            if lib:
                out.append((url, lib))
        except Exception:
            pass
    return out


def _tool_at(library, index):
    libs = _libraries(library)
    if not libs:
        raise ValueError(f"no tool library at {library}")
    lib = libs[0][1]
    if not 0 <= int(index) < lib.count:
        raise ValueError(f"no tool {index} in {library} ({lib.count} tools)")
    return lib.item(int(index))


# ------------------------------------------------------------------ the tools
def list_jobs():
    """The Fusion documents of Plan in Fusion jobs that are open now."""
    out = []
    for i in range(_app().documents.count):
        a = _app().documents.item(i).attributes.itemByName(*TAG)
        if a:
            out.append(a.value)
    return {"jobs": out}


def read_part_features(job):
    """The part as Fusion sees it: size, holes (diameter, side, depth, through, threaded), smallest inside corner, turned or not."""
    cam = _cam(job)
    return fs.read_features(cam.designRootOccurrence.bRepBodies.item(0))


def list_setups(job):
    """Every setup with its operations: whether each has a valid toolpath, and Fusion's warning or error on it."""
    cam = _cam(job)
    out = []
    for i in range(cam.setups.count):
        s = cam.setups.item(i)
        ops = []
        for j in range(s.operations.count):
            o = s.operations.item(j)
            ops.append({"name": o.name, "has_toolpath": bool(o.hasToolpath), "valid": bool(o.isToolpathValid),
                        "messages": fs.op_messages(o)})
        out.append({"name": s.name, "operations": ops})
    return {"setups": out}


def get_operation_info(job, setup, operation):
    """One operation: its tool, the main parameters (speeds, feeds, stepdown, cycle...), its toolpath state and Fusion's messages."""
    op = _operation(_setup(_cam(job), setup), operation)
    params = {}
    for n in PARAMS:
        p = op.parameters.itemByName(n)
        if p is not None:
            params[n] = p.expression
    return {"name": op.name, "tool": _tool_info(op.tool) if op.tool else None, "parameters": params,
            "has_toolpath": bool(op.hasToolpath), "valid": bool(op.isToolpathValid), "messages": fs.op_messages(op)}


def set_operation_parameter(job, setup, operation, name, value, quoted=False):
    """Set one operation parameter by its internal name (an expression with units, e.g. '1200 mm/min'; quoted=True for a choice such
    as 'flood'). The toolpath must be generated again afterwards."""
    op = _operation(_setup(_cam(job), setup), operation)
    fs.setp(op.parameters, name, value, enum=bool(quoted))
    return {"set": name, "now": op.parameters.itemByName(name).expression}


def get_tool_libraries():
    """The tool libraries Fusion offers: Autodesk's samples and, where this Fusion lists them, the local / cloud ones."""
    mgr = adsk.cam.CAMManager.get().libraryManager.toolLibraries
    urls = list(fs.LIBRARIES)
    for loc in _LOCATIONS:
        try:
            base = mgr.urlByLocation(getattr(adsk.cam.LibraryLocations, loc))
            urls += [u.toString() for u in mgr.childAssetURLs(base)]
        except Exception:
            pass
    return {"libraries": sorted(set(urls))}


def search_tools(type=None, diameter_min=0.0, diameter_max=1000.0, library=None, limit=30):
    """Tools by type (first word, e.g. 'flat', 'drill', 'tap', 'face') and diameter range in mm; each with its library and index
    (assign_tool / create_cam_operation take those)."""
    out = []
    for url, lib in _libraries(library):
        for i in range(lib.count):
            t = lib.item(i)
            info = _tool_info(t, url, i)
            if type and not str(info["type"] or "").startswith(type):
                continue
            if diameter_min <= info["diameter_mm"] <= diameter_max:
                out.append(info)
            if len(out) >= limit:
                return {"tools": out}
    return {"tools": out}


def assign_tool(job, setup, operation, library, index):
    """Give an operation another tool (from search_tools). Generate the toolpath again afterwards."""
    op = _operation(_setup(_cam(job), setup), operation)
    op.tool = _tool_at(library, index)
    return {"operation": op.name, "tool": _tool_info(op.tool)}


def get_available_machines():
    """Machines in Fusion's machine library (local, cloud and Autodesk's), with vendor and model."""
    mlib = adsk.cam.CAMManager.get().libraryManager.machineLibrary
    out = []
    for loc in _LOCATIONS:
        try:
            for u in mlib.childAssetURLs(mlib.urlByLocation(getattr(adsk.cam.LibraryLocations, loc))):
                m = mlib.machineAtURL(u)
                if m:
                    out.append({"url": u.toString(), "vendor": m.vendor, "model": m.model, "description": m.description})
        except Exception:
            pass
    return {"machines": out}


def get_machine_details(url):
    """One machine: vendor, model, description, whether it has a post and a simulation model."""
    m = adsk.cam.CAMManager.get().libraryManager.machineLibrary.machineAtURL(adsk.core.URL.create(url))
    if not m:
        raise ValueError(f"no machine at {url}")
    return {"vendor": m.vendor, "model": m.model, "description": m.description, "id": m.id, "has_post": bool(m.hasPost),
            "has_simulation_model": bool(m.hasSimulationModel)}


def assign_machine(job, setup, url):
    """Use this machine for a setup (Setup.machine)."""
    su = _setup(_cam(job), setup)
    m = adsk.cam.CAMManager.get().libraryManager.machineLibrary.machineAtURL(adsk.core.URL.create(url))
    if not m:
        raise ValueError(f"no machine at {url}")
    su.machine = m
    return {"setup": su.name, "machine": f"{m.vendor} {m.model}"}


def get_materials(job):
    """The stock materials this document's stock material library has."""
    cam = _cam(job)
    lib = cam.documentStockMaterialLibrary
    names = []
    try:
        for i in range(lib.count):
            names.append(lib.item(i).name)
    except Exception as ex:
        raise ValueError(f"this Fusion does not list its stock materials ({ex})")
    return {"materials": names}


def set_stock_material(job, setup, name):
    """Set a setup's stock material by name (from get_materials)."""
    cam = _cam(job)
    su = _setup(cam, setup)
    lib = cam.documentStockMaterialLibrary
    for i in range(lib.count):
        m = lib.item(i)
        if m.name == name:
            su.stockMaterial = m
            return {"setup": su.name, "stock_material": name}
    raise ValueError(f"no stock material {name!r}")


def configure_stock(job, setup, side_mm=None, top_mm=None, bottom_mm=None):
    """A setup's stock: offsets around the part (relative box) in mm; a value left out stays as it is."""
    pr = _setup(_cam(job), setup).parameters
    fs.setp(pr, "job_stockOffsetMode", "simple", enum=True)
    done = {}
    for names, v in ((("job_stockOffsetSides", "job_stockOffset"), side_mm), (("job_stockOffsetTop",), top_mm), (("job_stockOffsetBottom",), bottom_mm)):
        if v is not None:
            fs.setp_any(pr, names, f"{float(v)} mm")
            done[names[0]] = float(v)
    return {"set": done}


def create_cam_setup(job, name, up="+z", process="milling"):
    """A new setup on the job's part: milling or turning, its WCS Z pointing `up` (+z, -z, +x, ...)."""
    cam = _cam(job)
    body = cam.designRootOccurrence.bRepBodies.item(0)
    turning = process == "turning"
    si = cam.setups.createInput(adsk.cam.OperationTypes.TurningOperation if turning else adsk.cam.OperationTypes.MillingOperation)
    si.models = [body]
    si.stockMode = adsk.cam.SetupStockModes.RelativeCylinderStock if turning else adsk.cam.SetupStockModes.RelativeBoxStock
    su = cam.setups.add(si)
    su.name = name
    if up != "+z" or turning:
        fs.orient(su, body, up)
    return {"setup": su.name}


def create_cam_operation(job, setup, strategy, library, index, name, parameters=None):
    """A new operation: strategy (e.g. 'adaptive', 'contour2d', 'drill', 'face'), a tool from search_tools, a name, and parameters
    {internal name: expression}. Generate its toolpath afterwards."""
    su = _setup(_cam(job), setup)
    names = [s.name if hasattr(s, "name") else s for s in su.operations.compatibleStrategies]
    if strategy not in names:
        raise ValueError(f"strategy {strategy!r} is not available here: {', '.join(names)}")
    oi = su.operations.createInput(strategy)
    oi.tool = _tool_at(library, index)
    oi.displayName = name
    op = su.operations.add(oi)
    failed = {}
    for k, v in (parameters or {}).items():
        try:
            fs.setp(op.parameters, k, v)
        except Exception as ex:
            failed[k] = str(ex)[:200]
    return {"operation": op.name, "parameters_failed": failed}


def delete_operation(job, setup, operation):
    """Remove an operation."""
    _operation(_setup(_cam(job), setup), operation).deleteMe()
    return {"deleted": operation}


def generate_toolpath(job, setup=None, operation=None):
    """Generate (again) the toolpaths: one operation, one setup, or the whole job; then each operation's state and messages."""
    cam = _cam(job)
    if operation and setup:
        targets = [_operation(_setup(cam, setup), operation)]
    elif setup:
        su = _setup(cam, setup)
        targets = [su.operations.item(i) for i in range(su.operations.count)]
    else:
        targets = [cam.setups.item(i).operations.item(j) for i in range(cam.setups.count) for j in range(cam.setups.item(i).operations.count)]
    coll = adsk.core.ObjectCollection.create()
    for t in targets:
        coll.add(t)
    fs.wait_for(cam.generateToolpath(coll))
    return {"operations": [{"name": t.name, "valid": bool(t.isToolpathValid), "messages": fs.op_messages(t)} for t in targets]}


def check_toolpath(job, setup, operation):
    """Fusion's own check of one operation's toolpath (CAM.checkToolpath), and its messages."""
    cam = _cam(job)
    op = _operation(_setup(cam, setup), operation)
    out = cam.checkToolpath(op)
    return {"operation": op.name, "check": str(out), "valid": bool(op.isToolpathValid), "messages": fs.op_messages(op)}


def post_process(job, folder, filename, turning=False):
    """Post every operation of the job to G-code in `folder` (the job's inbox folder) with Autodesk's generic post; returns the file."""
    cam = _cam(job)
    ops = [cam.setups.item(i).operations.item(j) for i in range(cam.setups.count) for j in range(cam.setups.item(i).operations.count)]
    return {"nc": fs.post_program(_app(), cam, ops, folder, filename, filename, bool(turning))}


TOOLS = {f.__name__: f for f in (list_jobs, read_part_features, list_setups, get_operation_info, set_operation_parameter, get_tool_libraries,
                                 search_tools, assign_tool, get_available_machines, get_machine_details, assign_machine, get_materials,
                                 set_stock_material, configure_stock, create_cam_setup, create_cam_operation, delete_operation,
                                 generate_toolpath, check_toolpath, post_process)}


def call(tool, args):
    if tool not in TOOLS:
        raise ValueError(f"no tool {tool!r}: " + ", ".join(TOOLS))
    return TOOLS[tool](**args)
