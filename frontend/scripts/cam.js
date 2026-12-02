/* The sections of the studio's Machining step (laid out by machining.js): the machine, the machine tools (with speeds, feeds, what
   each one does and its G-code), the setups and the program. Everything is prepared automatically when a part is first opened; the
   person then changes tools, speeds, feeds, machines or the code itself, and approves. Plain JS, no library. One panel node per part
   survives page refreshes (typed code is never lost). */
"use strict";
const CAM_PANELS = new Map();
const CAM_TYPE = { end_mill: "End mill", face_mill: "Face mill", drill: "Twist drill", spot_drill: "Spot drill", tap: "Tap", centre_drill: "Centre drill",
  turn_rough: "Turning tool (rough)", turn_finish: "Turning tool (finish)", turn_groove: "Grooving / parting tool", turn_bore: "Boring bar" };
const CAM_TOOL_MATERIAL = { carbide: "Carbide", hss: "HSS", hss_e: "HSS-E (cobalt)", cermet: "Cermet", ceramic: "Ceramic", cbn: "CBN", pcd: "PCD" };

async function camGet(url) {
  const res = await fetch(url);
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || res.statusText);
  return data;
}
const camPost = (body) => workflowRequest("/api/cam", body);
const camNum = (v, d = 1) => (v === null || v === undefined || v === "" ? "–" : Number(v).toLocaleString(undefined, { maximumFractionDigits: d }));
const camProgramUrl = (s) => `/api/cam/program?result_id=${s.r.id}&part_id=${encodeURIComponent(s.it.part_id)}`;

function camPanel(r, it) {
  const key = `${r.id}:${it.part_id}`;
  if (CAM_PANELS.has(key)) return CAM_PANELS.get(key);
  const root = el("section", { class: "cam", "aria-label": `Machining for ${it.name}` });
  CAM_PANELS.set(key, root);
  const s = { r, it, lib: null, data: null, dirty: false, editTool: null, form: null, error: "" };
  camBusy(root, "Loading…");
  (async () => {
    try {
      s.lib = await camGet("/api/cam/library");
      s.data = await camGet(camProgramUrl(s));
      if (s.data.program) camRender(root, s);
      else await camGenerate(root, s, {});                                    // first open: everything is prepared at once
    } catch (error) { s.error = error.message; camRender(root, s); }
  })();
  return root;
}

const CAM_MARK = { done: "✓", running: "…", failed: "✕", note: "•" };

function camBusy(root, text, log = [], seconds = null) {
  root.replaceChildren(el("div", { class: "cam-busy", role: "status", "aria-live": "polite" },
    el("div", { class: "cam-busy-head" }, el("span", { class: "spinner", "aria-hidden": "true" }), el("b", { text }),
      seconds !== null ? el("span", { class: "cam-hint", text: `${Math.round(seconds)} s` }) : null),
    log.length ? camLog(log) : null));
}

function camLog(log) {
  return el("ol", { class: "cam-log" }, log.map((e) => el("li", { class: e.status },
    el("span", { class: "mark", "aria-hidden": "true", text: CAM_MARK[e.status] || "•" }), el("span", { class: "agent", text: e.agent }),
    el("span", { text: e.task }), e.seconds !== undefined ? el("span", { class: "cam-hint", text: `${e.seconds} s` }) : null,
    e.detail ? el("span", { class: "cam-hint", text: e.detail }) : null)));
}

async function camGenerate(root, s, extra) {
  camBusy(root, "Starting…");
  try {
    const { job } = await camPost({ action: "generate", result_id: s.r.id, part_id: s.it.part_id, llm: ($("#llm") && $("#llm").value) || s.r.llm, ...extra });
    for (;;) {                                                                // follow the orchestrator: which agent does what, live
      await new Promise((ok) => setTimeout(ok, 900));
      const st = await camGet(`/api/cam/job?id=${job}`);
      if (st.done) { if (st.error) throw new Error(st.error); break; }
      camBusy(root, st.stage, st.log, st.seconds);
    }
    s.data = await camGet(camProgramUrl(s));
    s.lib.machines = s.data.machines || s.lib.machines;
    s.dirty = false; s.editTool = null; s.form = null; s.error = "";
  } catch (error) { s.error = error.message; }
  camRender(root, s);
}

function camRender(root, s) {
  const p = s.data?.program;
  const alert = s.error ? el("p", { class: "cam-alert", role: "alert", text: s.error }) : null;
  if (!p) {
    const retry = el("button", { type: "button", class: "btn", text: "Prepare machining" });
    retry.addEventListener("click", () => camGenerate(root, s, {}));
    root.replaceChildren(...[el("header", { class: "cam-head" }, el("h4", { text: "Machining" })), alert, retry].filter(Boolean));
    return;
  }
  camStepRender(root, s);                                                   // the studio's Machining step (machining.js)
}

// ---------------------------------------------------------------- the job at a glance; material and machine can be changed here
function camJob(root, s) {
  const p = s.data.program;
  const mat = el("select", { id: `cam-mat-${s.it.part_id}` }, ...s.lib.materials.map((m) => el("option", { value: m.id, text: `${m.name} (ISO ${m.iso_group})` })));
  mat.value = p.material.id;
  const mach = el("select", { id: `cam-mach-${s.it.part_id}` }, ...s.lib.machines.filter((m) => m.kind === p.machine.kind || m.id === p.machine.id)
    .map((m) => el("option", { value: m.id, text: m.name })));
  mach.value = p.machine.id;
  const apply = el("button", { type: "button", class: "btn", text: "Apply", disabled: true });
  const changed = () => { apply.disabled = mat.value === p.material.id && mach.value === p.machine.id; };
  mat.addEventListener("change", changed); mach.addEventListener("change", changed);
  apply.addEventListener("click", () => camGenerate(root, s, { material_id: mat.value, machine_id: mach.value }));
  const facts = [["Process", p.process === "lathe" ? "Turning (2-axis lathe)" : "3-axis milling"], ["Stock", (p.stock_text || "–").toLowerCase()],
    ["Setups", String((p.setups || []).length)], ["Tools", String((p.tools || []).length)], ["Operations", String((p.ops || []).length)]];
  return el("section", { class: "cam-card" }, el("h5", { text: "Job" }),
    el("div", { class: "cam-job-edit" },
      el("label", { for: mat.id }, el("span", { text: "Material" }), mat),
      el("label", { for: mach.id }, el("span", { text: "Machine" }), mach), apply),
    el("dl", { class: "cam-facts" }, facts.map(([k, v]) => el("div", {}, el("dt", { text: k }), el("dd", { text: v })))));
}

// ---------------------------------------------------------------- the machine record
function camMachine(root, s) {
  const m = s.data.program.machine;
  const lathe = m.kind === "lathe";
  const travel = m.travel ? Object.entries(m.travel).map(([a, v]) => `${a.toUpperCase()} ${v}`).join(" · ") + " mm" : "–";
  const rows = [["Type", lathe ? `CNC lathe, ${m.axes || 2} axes` : `Vertical mill, ${m.axes || 3} axes`], ["Travel", travel],
    ["Spindle", `${camNum(m.min_rpm, 0)}–${camNum(m.max_rpm, 0)} rpm`], ["Feed", `up to ${camNum(m.max_feed, 0)} mm/min · rapid ${camNum(m.rapid, 0)} mm/min`],
    ["Tool changer", m.tool_change === "manual" ? "Manual (the program stops for each tool)" : `Automatic, ${m.tool_slots} positions`],
    ["Arcs", { ijk: "G2/G3 with I J K centre", r: "G2/G3 with radius R", lines: "Straight-line moves only" }[m.arc] || m.arc || "–"],
    ["Drilling cycles", m.canned_cycles ? "G81 / G83 / G84" : "Written out move by move"],
    ["Tool length compensation", m.tool_length_comp ? "G43 H" : "No"], ["Work offsets", (m.work_offsets || []).join(", ") || "–"]];
  const edit = el("button", { type: "button", class: "btn secondary", text: m.source === "seed" ? "Copy and edit" : "Edit" });
  edit.addEventListener("click", () => { s.form = camMachineForm(root, s, m); camRender(root, s); });
  const add = el("button", { type: "button", class: "btn secondary", text: "Add a machine" });
  add.addEventListener("click", () => { s.form = camMachineForm(root, s, null); camRender(root, s); });
  const del = m.source === "user" ? el("button", { type: "button", class: "btn danger", text: "Delete" }) : null;
  del?.addEventListener("click", async () => {
    if (!confirm(`Delete the machine "${m.name}"? A machine with an approved program is archived instead.`)) return;
    try { const out = await camPost({ action: "machine_delete", id: m.id }); s.lib.machines = out.machines; await camGenerate(root, s, { material_id: s.data.program.material.id }); }
    catch (error) { s.error = error.message; camRender(root, s); }
  });
  return el("section", { class: "cam-card" },
    el("div", { class: "cam-card-head" }, el("h5", { text: `Machine · ${m.name}` }), el("div", { class: "cam-actions" }, edit, add, del)),
    s.form?.kind === "machine" ? s.form.node : null,
    el("dl", { class: "cam-facts" }, rows.map(([k, v]) => el("div", {}, el("dt", { text: k }), el("dd", { text: v })))));
}

// ---------------------------------------------------------------- machine tools: the main table, editable per row
function camTools(root, s) {
  const p = s.data.program, lathe = p.process === "lathe";
  const head = ["T", "Tool", "Type", "Ø mm", "Flutes", "Flute / reach mm", "Length mm", "Tool material", "Speed", "Feed", "Used for", "Code"];
  const body = [];
  for (const t of p.tools) {
    const edit = el("button", { type: "button", class: "btn secondary small", text: s.editTool === t.id ? "Close" : "Change", "aria-expanded": String(s.editTool === t.id),
      "aria-label": `Change T${t.number} ${t.name}` });
    edit.addEventListener("click", () => { s.editTool = s.editTool === t.id ? null : t.id; camRender(root, s); });
    body.push(el("tr", { class: s.editTool === t.id ? "editing" : "" },
      el("td", { class: "num strong", text: `T${t.number}` }), el("td", { class: "tool-name" }, el("span", { class: "tool-title", text: t.name }), edit),
      el("td", { text: CAM_TYPE[t.type] || t.type || "–" }),
      el("td", { class: "num", text: t.diameter ? camNum(t.diameter, 2) : "–" }), el("td", { class: "num", text: t.flutes || "–" }),
      el("td", { class: "num", text: t.flute_length ? camNum(t.flute_length) : "–" }), el("td", { class: "num", text: t.overall_length ? camNum(t.overall_length) : "–" }),
      el("td", { text: CAM_TOOL_MATERIAL[t.tool_material] || t.tool_material || "–" }),
      el("td", { class: "num", text: `${t.speeds.map((v) => camNum(v, 0)).join(" / ")} ${String(t.speed_unit).startsWith("m/min") ? "m/min" : "rpm"}` }),
      el("td", { class: "num", text: `${t.feeds.map((v) => camNum(v, 3)).join(" / ")} ${t.feed_unit}` }),
      el("td", { class: "ops" }, el("ul", {}, camMerge(t.ops).map((o) => el("li", { text: o })))),
      el("td", { class: "code-cell" }, (() => {
        const b = el("button", { type: "button", class: `btn small ${s.codeTool === t.id ? "" : "secondary"} cam-code-btn`, "aria-expanded": String(s.codeTool === t.id),
          "aria-label": `G-code of T${t.number} ${t.name}`, text: s.codeTool === t.id ? "Hide code" : "</> Code" });
        b.addEventListener("click", () => { s.codeTool = s.codeTool === t.id ? null : t.id; camRender(root, s); });
        return b;
      })())));
    if (s.codeTool === t.id) body.push(el("tr", { class: "cam-code-row" }, el("td", { colspan: String(head.length) }, camToolCode(root, s, t))));
    if (s.editTool === t.id) body.push(el("tr", { class: "cam-edit-row" }, el("td", { colspan: String(head.length) }, camToolEditor(root, s, t, lathe))));
  }
  const add = el("button", { type: "button", class: "btn secondary", text: "Add a tool to the library" });
  add.addEventListener("click", () => { s.form = camToolForm(root, s); camRender(root, s); });
  return el("section", { class: "cam-card" },
    el("div", { class: "cam-card-head" }, el("h5", { text: "Machine tools" }), el("div", { class: "cam-actions" }, add)),
    s.form?.kind === "tool" ? s.form.node : null,
    el("div", { class: "cam-table-wrap", tabindex: "0", role: "region", "aria-label": "Machine tools" },
      el("table", { class: "cam-table" }, el("thead", {}, el("tr", {}, head.map((h) => el("th", { scope: "col", text: h })))), el("tbody", {}, body))),
    el("p", { class: "cam-hint", text: lathe ? "Turning speeds are cutting speeds (m/min), kept constant by the spindle; drills show spindle speed. Feeds are per spindle turn."
      : "Speeds are spindle speeds; feeds are table feeds in mm per minute." }));
}

// each operation's block of the program: "(OP n: …" up to the next operation or setup (1-based first and last line)
function camOpRanges(code) {
  const lines = code.split("\n"), out = {};
  let op = null;
  lines.forEach((l, i) => {
    const m = l.match(/\(\s*OP\s+(\d+)\s*:/i);
    if (m) { op = Number(m[1]); out[op] = [i + 1, i + 1]; }
    else if (/\(\s*SETUP\s+\d+\s*:/i.test(l)) op = null;
    if (op !== null) out[op][1] = i + 1;
  });
  return out;
}

// a tool's G-code: every operation it does, with its lines (the first 60 shown; all of them in Program)
function camToolCode(root, s, t) {
  const p = s.data.program;
  const ranges = s.opRanges?.version === p.version ? s.opRanges.map : (s.opRanges = { version: p.version, map: camOpRanges(p.code) }).map;
  const lines = p.code.split("\n"), SHOW = 60;
  const ops = p.ops.filter((o) => o.number === t.number);
  return el("div", { class: "cam-toolcode" }, ops.map((o) => {
    const [a, b] = ranges[o.id] || [0, -1];
    const n = Math.max(0, b - a + 1), part = lines.slice(a - 1, Math.min(b, a - 1 + SHOW));
    const open = el("button", { type: "button", class: "btn secondary small", text: n > SHOW ? `Open all ${n.toLocaleString()} lines in Program` : "Edit in Program" });
    open.addEventListener("click", () => {
      if (root.classList.contains("cam-step")) { s.tab = "program"; s.gotoLine = a; camRender(root, s); }
      else camGoto(root.querySelector(".cam-code"), a);
    });
    const setup = p.setups.find((x) => x.id === o.setup) || {};
    return el("section", { class: "cam-toolcode-op" },
      el("header", {}, el("b", { text: `OP ${o.id} · ${o.title}` }),
        el("span", { class: "cam-hint", text: `Setup ${o.setup}${setup.offset ? ` · ${setup.offset}` : ""} · lines ${a.toLocaleString()}–${b.toLocaleString()}` }), open),
      part.length ? el("div", { class: "m3d-code", tabindex: "0", role: "region", "aria-label": `G-code of operation ${o.id}` },
        el("pre", { class: "g", "aria-hidden": "true", text: part.map((_, i) => a + i).join("\n") }), el("pre", { class: "c", text: part.join("\n") }))
        : el("p", { class: "cam-hint", text: "This operation has no lines in the program." }));
  }));
}

// "Rough every level…" twice (two setups) reads as one line "… (2 setups)"
function camMerge(list) {
  const n = new Map();
  for (const x of list) n.set(x, (n.get(x) || 0) + 1);
  return [...n].map(([x, k]) => (k > 1 ? `${x} (×${k})` : x));
}

function camToolEditor(root, s, t, lathe) {
  const p = s.data.program;
  const same = s.lib.tools.filter((x) => x.type === t.type);
  const pick = el("select", { id: `cam-pick-${t.id}` }, ...same.map((x) => el("option", { value: x.id, text: x.name })));
  pick.value = t.id;
  const turning = lathe && String(t.speed_unit).startsWith("m/min");
  const speed = el("input", { id: `cam-sp-${t.id}`, type: "number", min: "1", step: "any", value: t.speeds[0] ?? "", inputmode: "decimal" });
  const feed = el("input", { id: `cam-fd-${t.id}`, type: "number", min: "0.001", step: "any", value: t.feeds[0] ?? "", inputmode: "decimal" });
  const msg = el("p", { class: "cam-hint", "aria-live": "polite" });
  const apply = el("button", { type: "button", class: "btn", text: "Apply" });
  const cancel = el("button", { type: "button", class: "btn secondary", text: "Cancel" });
  cancel.addEventListener("click", () => { s.editTool = null; camRender(root, s); });
  apply.addEventListener("click", () => {
    const c = JSON.parse(JSON.stringify(p.choice || {}));
    const id = pick.value;
    for (const role of Object.keys(c.tools || {})) if (c.tools[role] === t.id) c.tools[role] = id;
    for (const h of c.holes || []) { if (h.drill === t.id) h.drill = id; if (h.tap === t.id) h.tap = id; }
    const sp = Number(speed.value), fd = Number(feed.value);
    if (!(sp > 0) || !(fd > 0)) { msg.textContent = "Enter a speed and a feed greater than zero."; return; }
    c.cutting = { ...(c.cutting || {}), [id]: turning ? { vc: sp, fz: fd } : lathe ? { rpm: sp, fz: fd } : { rpm: sp, feed: fd } };
    camGenerate(root, s, { material_id: p.material.id, machine_id: p.machine.id, choice: c });
  });
  return el("div", { class: "cam-edit" },
    el("label", { for: pick.id }, el("span", { text: "Tool" }), pick),
    el("label", { for: speed.id }, el("span", { text: turning ? "Cutting speed (m/min)" : "Spindle speed (rpm)" }), speed),
    el("label", { for: feed.id }, el("span", { text: lathe ? "Feed (mm/rev)" : "Feed (mm/min)" }), feed),
    el("div", { class: "cam-actions" }, apply, cancel), msg);
}

function camToolForm(root, s) {
  const lathe = s.data.program.process === "lathe";
  const f = { type: lathe ? "turn_finish" : "end_mill", tool_material: "carbide" };
  const field = (label, key, type = "number", extra = {}) => {
    const id = `cam-tf-${key}`;
    const i = el("input", { id, type, step: "any", ...extra });
    i.addEventListener("input", () => { f[key] = type === "number" ? (i.value === "" ? null : Number(i.value)) : i.value; });
    return el("label", { for: id }, el("span", { text: label }), i);
  };
  const sel = (label, key, options) => {
    const id = `cam-tf-${key}`;
    const x = el("select", { id }, ...Object.entries(options).map(([v, t]) => el("option", { value: v, text: t })));
    x.value = f[key]; x.addEventListener("change", () => { f[key] = x.value; });
    return el("label", { for: id }, el("span", { text: label }), x);
  };
  const msg = el("p", { class: "cam-hint", "aria-live": "polite" });
  const save = el("button", { type: "button", class: "btn", text: "Save the tool" });
  const cancel = el("button", { type: "button", class: "btn secondary", text: "Cancel" });
  cancel.addEventListener("click", () => { s.form = null; camRender(root, s); });
  save.addEventListener("click", async () => {
    try { const out = await camPost({ action: "tool_save", tool: f }); s.lib.tools = out.tools; s.form = null; camRender(root, s); }
    catch (error) { msg.textContent = error.message; }
  });
  const node = el("fieldset", { class: "cam-form" }, el("legend", { text: "New tool" }),
    el("div", { class: "cam-grid" }, field("Name", "name", "text", { maxlength: "120" }), sel("Type", "type", CAM_TYPE),
      field("Diameter (mm)", "diameter"), field("Flutes / teeth", "flutes", "number", { step: "1", min: "1" }), field("Flute length (mm)", "flute_length"),
      field("Overall length (mm)", "overall_length"), sel("Tool material", "tool_material", CAM_TOOL_MATERIAL), field("Corner / nose radius (mm)", "corner_radius"),
      field("Thread pitch (taps, mm)", "pitch")),
    el("p", { class: "cam-hint", text: "A saved tool appears in the Tool list of every row of the same type; its speeds and feeds start from the library data for its type." }),
    el("div", { class: "cam-actions" }, save, cancel), msg);
  return { kind: "tool", node };
}

// ---------------------------------------------------------------- setups and operations
function camSetups(s) {
  const p = s.data.program;
  const lathe = p.process === "lathe";
  return el("section", { class: "cam-card" }, el("h5", { text: "Setups and operations" }),
    el("ol", { class: "cam-setups" }, (p.setups || []).map((x) => el("li", {}, el("b", { text: `Setup ${x.id} · ${x.offset} · ${x.title}` }), el("span", { text: x.note || "" })))),
    el("div", { class: "cam-table-wrap", tabindex: "0", role: "region", "aria-label": "Operations" },
      el("table", { class: "cam-table" },
        el("thead", {}, el("tr", {}, ["#", "Setup", "Operation", "Tool", "Speed", "Feed"].map((h) => el("th", { scope: "col", text: h })))),
        el("tbody", {}, (p.ops || []).map((o) => el("tr", {}, el("td", { class: "num", text: o.id }), el("td", { class: "num", text: o.setup }), el("td", { text: o.title }),
          el("td", { text: `T${o.number} ${o.tool}` }),
          el("td", { class: "num", text: lathe && !["drill", "centre"].includes(o.kind) ? `${camNum(o.vc, 0)} m/min` : `${camNum(o.rpm, 0)} rpm` }),
          el("td", { class: "num", text: `${camNum(o.feed, 3)} ${lathe ? "mm/rev" : "mm/min"}` })))))));
}

// ---------------------------------------------------------------- what to look at before running, and why the plan is what it is
function camChecks(s) {
  const p = s.data.program;
  const important = [...(p.notes || []).filter((n) => !/\bAI\b/.test(n)), ...(p.warnings || [])];
  const reasons = p.reasons || [];
  if (!important.length && !reasons.length && !(p.process_log || []).length) return null;
  return el("section", { class: "cam-card" }, el("h5", { text: "Check before running" }),
    important.length ? el("ul", { class: "cam-warnings" }, important.map((t) => el("li", { text: t }))) : el("p", { class: "cam-hint", text: "Nothing to flag." }),
    reasons.length ? el("details", { class: "cam-why" }, el("summary", { text: "Why this machine, setup and tools" }), el("ul", {}, reasons.map((t) => el("li", { text: t })))) : null,
    (p.process_log || []).length ? el("details", { class: "cam-why" }, el("summary", { text: "How this was prepared" }), camLog(p.process_log)) : null);
}

// ---------------------------------------------------------------- the G-code: its own section, editable, checked as you type
function camCode(root, s) {
  const p = s.data.program;
  const gutter = el("pre", { class: "cam-gutter", "aria-hidden": "true" });
  const area = el("textarea", { id: `cam-code-${s.it.part_id}`, class: "cam-code", spellcheck: "false", wrap: "off" });
  area.value = p.code;
  const badge = el("span", { class: "cam-chip" });
  const issues = el("ul", { class: "cam-issues", "aria-live": "polite" });
  const save = el("button", { type: "button", class: "btn", text: "Save changes", disabled: true });
  const discard = el("button", { type: "button", class: "btn secondary", text: "Discard changes", disabled: true });
  const who = el("input", { id: `cam-who-${s.it.part_id}`, type: "text", maxlength: "80", autocomplete: "name" });
  const approve = el("button", { type: "button", class: "btn", text: "Approve for the machine" });
  const msg = el("p", { class: "cam-hint", "aria-live": "polite" });
  let timer = null;
  const lines = () => { const n = area.value.split("\n").length; gutter.textContent = Array.from({ length: n }, (_, i) => i + 1).join("\n"); };
  const show = (chk) => {
    const n = (chk.errors || 0) + (chk.warnings || 0);
    badge.className = `cam-chip ${n ? "todo" : "ok"}`;
    badge.textContent = n ? `${n} to review` : "Checked: nothing to review";
    issues.replaceChildren(...chk.issues.slice(0, 60).map((i) => {
      const b = el("button", { type: "button", class: "cam-issue warning", text: `${i.line ? `Line ${i.line}: ` : ""}${i.text}` });
      b.addEventListener("click", () => camGoto(area, i.line));
      return el("li", {}, b);
    }));
    approve.disabled = p.status === "approved" || s.dirty || chk.errors > 0;
    approve.title = chk.errors > 0 ? "Review the marked lines before approving the program for a machine" : "";
  };
  area.addEventListener("scroll", () => { gutter.scrollTop = area.scrollTop; });
  area.addEventListener("input", () => {
    lines(); s.dirty = true; save.disabled = false; discard.disabled = false; approve.disabled = true;
    clearTimeout(timer);
    timer = setTimeout(async () => {
      try { show((await camPost({ action: "check", result_id: s.r.id, part_id: s.it.part_id, code: area.value, machine_id: p.machine.id })).check); }
      catch (error) { msg.textContent = error.message; }
    }, 600);
  });
  save.addEventListener("click", async () => {
    save.disabled = true; msg.textContent = "Saving…";
    try {
      await camPost({ action: "save", result_id: s.r.id, part_id: s.it.part_id, code: area.value, base_version: p.version, note: "edited in the code" });
      s.data = await camGet(camProgramUrl(s));
      s.dirty = false; camRender(root, s);
    } catch (error) { msg.textContent = error.message; save.disabled = false; }
  });
  discard.addEventListener("click", () => { area.value = p.code; s.dirty = false; lines(); show(s.data.check); save.disabled = true; discard.disabled = true; msg.textContent = ""; });
  approve.addEventListener("click", async () => {
    if (!who.value.trim()) { msg.textContent = "Type your name to approve."; who.focus(); return; }
    if (!confirm(`Approve this program as ${who.value.trim()}? Prove it on the machine first (dry run, single block).`)) return;
    try {
      await camPost({ action: "approve", result_id: s.r.id, part_id: s.it.part_id, version: p.version, who: who.value.trim() });
      s.data = await camGet(camProgramUrl(s)); camRender(root, s);
    } catch (error) { msg.textContent = error.message; }
  });
  lines(); show(s.data.check);
  return el("section", { class: "cam-card cam-code-card" },
    el("div", { class: "cam-card-head" }, el("h5", {}, el("label", { for: area.id, text: "G-code program" })), el("div", { class: "cam-actions" }, badge)),
    el("div", { class: "cam-code-box" }, gutter, area),
    issues,
    el("div", { class: "cam-actions cam-code-actions" }, save, discard,
      p.status === "approved" ? el("span", { class: "cam-chip ok", text: `Approved by ${p.approved_by}` })
        : el("span", { class: "cam-approve" }, el("label", { for: who.id, text: "Approved by" }), who, approve)),
    msg);
}

function camGoto(area, line) {
  if (!line) return;
  const all = area.value.split("\n");
  const start = all.slice(0, line - 1).reduce((n, l) => n + l.length + 1, 0);
  area.focus(); area.setSelectionRange(start, start + (all[line - 1] || "").length);
  area.scrollTop = Math.max(0, (line - 5) * (parseFloat(getComputedStyle(area).lineHeight) || 18));
}

// ---------------------------------------------------------------- add / edit a machine
function camMachineForm(root, s, m) {
  const base = m || s.lib.machines.find((x) => x.id === "generic-mill-iso") || {};
  const f = JSON.parse(JSON.stringify(base));
  if (!m) { f.name = ""; f.extra_codes = []; } else if (m.source === "seed") f.name = `${m.name} (my copy)`;
  const uid = (k) => `cam-mf-${k}`;
  const input = (label, key, type = "text", extra = {}) => {
    const i = el("input", { id: uid(key), type, value: type === "checkbox" ? undefined : f[key] ?? "", ...extra });
    if (type === "checkbox") { i.checked = Boolean(f[key]); i.addEventListener("change", () => { f[key] = i.checked; }); }
    else i.addEventListener("input", () => { f[key] = type === "number" ? Number(i.value) : i.value; });
    return type === "checkbox" ? el("label", { for: uid(key), class: "check" }, i, el("span", { text: label }))
      : el("label", { for: uid(key) }, el("span", { text: label }), i);
  };
  const select = (label, key, options) => {
    const x = el("select", { id: uid(key) }, ...options.map(([v, t]) => el("option", { value: v, text: t })));
    x.value = f[key]; x.addEventListener("change", () => { f[key] = x.value; });
    return el("label", { for: uid(key) }, el("span", { text: label }), x);
  };
  const lines = (label, key) => {
    const t = el("textarea", { id: uid(key), rows: "3", spellcheck: "false" });
    t.value = (f[key] || []).join("\n");
    t.addEventListener("input", () => { f[key] = t.value.split("\n").map((x) => x.trimEnd()).filter(Boolean); });
    return el("label", { for: uid(key), class: "wide" }, el("span", { text: label }), t);
  };
  const travel = { ...(f.travel || {}) };
  const tr = (a) => { const i = el("input", { id: uid(`t${a}`), type: "number", min: "1", value: travel[a] ?? "" });
    i.addEventListener("input", () => { travel[a] = Number(i.value); }); return el("label", { for: uid(`t${a}`) }, el("span", { text: `${a.toUpperCase()} travel (mm)` }), i); };
  const offsets = el("input", { id: uid("wo"), type: "text", value: (f.work_offsets || []).join(", ") });
  const extra = el("input", { id: uid("ex"), type: "text", value: (f.extra_codes || []).join(", ") });
  const msg = el("p", { class: "cam-hint", "aria-live": "polite" });
  const save = el("button", { type: "button", class: "btn", text: "Save and use this machine" });
  const cancel = el("button", { type: "button", class: "btn secondary", text: "Cancel" });
  cancel.addEventListener("click", () => { s.form = null; camRender(root, s); });
  save.addEventListener("click", async () => {
    f.travel = Object.fromEntries(Object.entries(travel).filter(([a]) => (f.kind === "lathe" ? ["x", "z"] : ["x", "y", "z"]).includes(a)));
    f.work_offsets = offsets.value.split(",").map((x) => x.trim().toUpperCase()).filter(Boolean);
    f.extra_codes = extra.value.split(",").map((x) => x.trim().toUpperCase()).filter(Boolean);
    try {
      const out = await camPost({ action: "machine_save", machine: f, id: m && m.source === "user" ? m.id : null });
      s.lib.machines = out.machines;
      await camGenerate(root, s, { material_id: s.data.program.material.id, machine_id: out.machine.id });
    } catch (error) { msg.textContent = error.message; }
  });
  const node = el("fieldset", { class: "cam-form" }, el("legend", { text: m ? "Edit the machine" : "New machine" }),
    el("div", { class: "cam-grid" },
      input("Name", "name", "text", { maxlength: "120" }), select("Kind", "kind", [["mill", "Mill"], ["lathe", "Lathe"]]),
      tr("x"), tr("y"), tr("z"),
      input("Max spindle speed (rpm)", "max_rpm", "number"), input("Min spindle speed (rpm)", "min_rpm", "number"),
      input("Max feed (mm/min)", "max_feed", "number"), input("Rapid (mm/min)", "rapid", "number"),
      input("Tool positions", "tool_slots", "number"), select("Tool change", "tool_change", [["auto", "Automatic"], ["manual", "Manual"]]),
      select("Arcs", "arc", [["ijk", "G2/G3 with I J K"], ["r", "G2/G3 with R"], ["lines", "Straight lines only"]]),
      select("Comments", "comment", [["paren", "( like this )"], ["semicolon", "; like this"]]), input("Decimals", "decimals", "number", { min: "0", max: "5" }),
      el("label", { for: offsets.id }, el("span", { text: "Work offsets" }), offsets), el("label", { for: extra.id }, el("span", { text: "Extra codes the control accepts" }), extra),
      input("Drilling cycles (G81/G83/G84)", "canned_cycles", "checkbox"), input("Tool length compensation (G43 H)", "tool_length_comp", "checkbox"),
      input("Line numbers (N)", "line_numbers", "checkbox"),
      lines("Program start lines ({program} {name})", "start"), lines("Tool change lines ({tool} {tool_name} {tool_change})", "tool_change_block"),
      lines("Safe / home position lines", "home"), lines("Program end lines", "end")),
    el("p", { class: "cam-hint", text: "Everything a controller does differently is set here; the program itself uses only the common ISO 6983 words." }),
    el("div", { class: "cam-actions" }, save, cancel), msg);
  return { kind: "machine", node };
}
