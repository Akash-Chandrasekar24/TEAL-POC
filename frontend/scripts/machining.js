/* Step 4 of the studio: Machining. One built part at a time, two views:
   - Tools & operations: machine tools (each with its G-code under a Code button), setups and operations, machine, job, review notes.
   - Program: the full G-code, checked as it is edited, saved and approved (cam.js editor).
   Plain JS. The panel state lives in cam.js's `s` (camPanel); camRender calls camStepRender for this page. */
"use strict";
let CAM_STEP = { rid: null, part: null, root: null };

// ---------------------------------------------------------------- entry: the studio shows step 4
window.camStepOpen = async function (host) {
  const rid = (location.hash.match(/^#([0-9a-f]{12})/) || [])[1];
  if (!host) return;
  if (!rid) { host.replaceChildren(el("div", { class: "mstep-empty card" }, el("p", { text: "Open a drawing and build a part first." }))); return; }
  const wanted = window.camStepSelect || CAM_STEP.part;
  if (CAM_STEP.rid === rid && CAM_STEP.root && (!wanted || wanted === CAM_STEP.part)) {
    if (CAM_STEP.root.parentNode !== host) host.replaceChildren(CAM_STEP.root);
    return;
  }
  host.replaceChildren(el("div", { class: "mstep-empty card" }, el("span", { class: "spinner", "aria-hidden": "true" }), el("p", { text: "Loading the built parts…" })));
  let parts = [];
  try {
    const d = await (await fetch(`/api/parts/${rid}`)).json();
    const names = Object.fromEntries((d.parts || []).map((p) => [p.id, p.list?.draft?.part_name || p.name]));
    parts = (d.batch?.items || []).filter((i) => ["awaiting_review", "accepted", "exported"].includes(i.status) || (i.job_id && i.status === "built"))
      .map((i) => ({ part_id: i.part_id, name: names[i.part_id] || i.name, fusion_job: i.fusion_job || null, status: i.status }));
  } catch { /* shown below */ }
  if (!parts.length) {
    host.replaceChildren(el("div", { class: "mstep-empty card" }, el("h3", { text: "Nothing to machine yet" }),
      el("p", { class: "hint", text: "Build a part first: machining starts from its STEP file, which goes to Fusion when the build finishes." }),
      el("button", { type: "button", class: "btn secondary", text: "Go to Build", onclick: () => window.studioNavigate?.(3) })));
    return;
  }
  const part = parts.find((p) => p.part_id === wanted) || parts[0];
  window.camStepSelect = null;
  CAM_STEP = { rid, part: part.part_id, parts, root: null };
  const nice = String(part.name || part.part_id).replace(/^./, (c) => c.toUpperCase());
  const it = { part_id: part.part_id, name: nice };
  let program = null;
  try { program = (await camGet(`/api/cam/program?result_id=${rid}&part_id=${encodeURIComponent(part.part_id)}`)).program; } catch { /* none yet */ }
  if (program) { camStepProgram(host, rid, it); return; }                      // a program came back (or was made): show it
  const root = el("section", { class: "cam cam-step fz", "aria-label": `Machining for ${nice}` });
  CAM_STEP.root = root;
  host.replaceChildren(root);
  camFusionFlow(root, { rid, it, name: part.fusion_job, status: part.status });
};

// The program view (tools, operations, G-code, approval): cam.js's panel. `auto`: prepare it with the database when there is none.
function camStepProgram(host, rid, it) {
  const root = camPanel({ id: rid, llm: null }, it);
  root.classList.add("cam-step");
  CAM_STEP.root = root;
  host.replaceChildren(root);
}

function camStepPicker() {
  const parts = CAM_STEP.parts || [];
  if (parts.length < 2) return null;
  const x = el("select", { id: "mstep-part" }, parts.map((q) => el("option", { value: q.part_id, text: q.name })));
  x.value = CAM_STEP.part;
  x.addEventListener("change", () => { const host = CAM_STEP.root?.parentNode; window.camStepSelect = x.value; CAM_STEP.root = null; window.camStepOpen(host); });
  return el("label", { class: "mstep-part" }, el("span", { text: "Part" }), x);
}

// ---------------------------------------------------------------- the page (called by camRender for a .cam-step panel)
function camStepRender(root, s) {
  s.tab = s.tab || "tables";
  const p = s.data.program;
  const tabs = [["tables", "Tools & operations"], ["program", "Program"]];
  const bar = el("div", { class: "mstep-tabs", role: "tablist", "aria-label": "Machining views" }, tabs.map(([k, label]) => {
    const b = el("button", { type: "button", role: "tab", id: `mtab-${k}`, "aria-selected": String(s.tab === k), "aria-controls": `mpanel-${k}`,
      class: `mstep-tab${s.tab === k ? " on" : ""}`, tabindex: s.tab === k ? "0" : "-1", text: label });
    b.addEventListener("click", () => { s.tab = k; camRender(root, s); });
    b.addEventListener("keydown", (e) => {
      const i = tabs.findIndex(([x]) => x === k);
      const next = e.key === "ArrowRight" ? tabs[(i + 1) % tabs.length] : e.key === "ArrowLeft" ? tabs[(i + tabs.length - 1) % tabs.length] : null;
      if (next) { s.tab = next[0]; camRender(root, s); root.querySelector(`#mtab-${next[0]}`)?.focus(); }
    });
    return b;
  }));
  const panel = el("div", { class: "mstep-panel", role: "tabpanel", id: `mpanel-${s.tab}`, "aria-labelledby": `mtab-${s.tab}` });
  if (s.tab === "tables") panel.append(el("div", { class: "mstep-tables" }, ...[camTools(root, s), camSetups(s), el("div", { class: "mstep-two" },
    ...[camMachine(root, s), camJob(root, s)].filter(Boolean)), camChecks(s)].filter(Boolean)));
  else panel.append(camCode(root, s));
  root.replaceChildren(...[camStepHead(root, s), s.error ? el("p", { class: "cam-alert", role: "alert", text: s.error }) : null, bar, panel].filter(Boolean));
  if (s.tab === "program" && s.gotoLine) { const a = root.querySelector(".cam-code"); camGoto(a, s.gotoLine); s.gotoLine = null; }
}

function camStepHead(root, s) {
  const p = s.data.program;
  const approved = p.status === "approved";
  const parts = CAM_STEP.parts || [];
  const picker = parts.length > 1 ? el("label", { class: "mstep-part" }, el("span", { text: "Part" }), (() => {
    const x = el("select", { id: "mstep-part" }, parts.map((q) => el("option", { value: q.part_id, text: q.name })));
    x.value = s.it.part_id;
    x.addEventListener("change", () => { window.camStepSelect = x.value; CAM_STEP.root = null; window.camStepOpen(root.parentNode); });
    return x;
  })()) : null;
  const again = el("button", { type: "button", class: "btn secondary small", text: "Prepare again" });
  again.addEventListener("click", () => {
    if (s.dirty && !confirm("Your unsaved changes to the code will be lost. Continue?")) return;
    camGenerate(root, s, { material_id: p.material.id, machine_id: p.machine.id });
  });
  const dl = el("a", { class: "btn secondary small", href: `/api/cam/download?result_id=${s.r.id}&part_id=${encodeURIComponent(s.it.part_id)}&version=${p.version}`,
    text: approved ? "Download .nc" : "Download .nc (draft)" });
  const fusion = el("a", { class: "btn secondary small", title: "Job file and script for Autodesk Fusion CAM",
    href: `/api/cam/fusion?result_id=${s.r.id}&part_id=${encodeURIComponent(s.it.part_id)}&version=${p.version}`, text: "Fusion job" });
  const send = el("button", { type: "button", class: "btn small", text: "Machine in Fusion again",
    title: "Fusion reads the part again and lists its machines, tools and materials; you confirm the choice; Fusion machines it and posts the code" });
  send.addEventListener("click", () => {
    if (s.dirty && !confirm("Your unsaved changes to the code will be lost. Continue?")) return;
    const host = root.parentNode, box = el("section", { class: "cam cam-step fz" });
    CAM_STEP.root = box; host.replaceChildren(box);
    camFusionFlow(box, { rid: s.r.id, it: s.it, name: null, fresh: true });
  });
  return el("header", { class: "mstep-head" }, picker,
    el("div", { class: "mstep-title" }, el("h3", { text: s.it.name }),
      el("p", { text: `${p.material.name} · ${p.machine.name} · ${p.process === "lathe" ? "turning" : "3-axis milling"} · ${(p.setups || []).length} setup(s), ${(p.tools || []).length} tools` })),
    el("span", { class: `cam-chip ${approved ? "ok" : "todo"}`, text: approved ? `Approved by ${p.approved_by}` : "Not approved yet" }),
    el("div", { class: "cam-actions" }, send, again, dl, fusion));
}

// Machining in Fusion, with the person in between:
// 1. The built part's STEP is already in Fusion's inbox (handed over when the build finished): Fusion imports it, checks it against
//    SolidWorks, reads its features and lists its machines, tools and materials; the agent recommends (Fusion's tools first).
// 2. The configuration screen: machine, material and stock, tools, the operations this makes (previewed), the summary. Nothing runs in
//    Fusion until Confirm & Generate CAM. 3. Fusion builds, generates and posts; the agent fixes what Fusion reports; the G-code comes
//    back as a program for approval. The database planner stays as the fallback when Fusion is not there.
const FUSION_PICKUP_S = 90;                                                   // no pick-up by then: say why it may be waiting
async function camFusionFollow(name, box, until, onSlow) {
  let cancelled = false, slow = false;
  const state = el("p", { class: "fz-state", text: "Waiting for Fusion…" });
  const cancel = el("button", { type: "button", class: "btn secondary small", text: "Cancel" });
  cancel.addEventListener("click", async () => {
    cancelled = true; cancel.disabled = true;
    try { await camPost({ action: "fusion_cancel", name }); } catch (e) { box.append(el("p", { class: "cam-alert", text: e.message })); }
  });
  box.replaceChildren(el("div", { class: "fz-wait" }, el("span", { class: "spinner", "aria-hidden": "true" }), state, cancel));
  const t0 = Date.now();
  let st = { state: "waiting" };
  try {
    for (;;) {
      st = await camGet(`/api/cam/fusion_status?name=${encodeURIComponent(name)}`);
      if ([...until, "cancelled"].includes(st.state)) break;
      const secs = Math.round((Date.now() - t0) / 1000);
      state.textContent = st.state === "recommending" ? `Fusion has read the part: the AI is choosing machine, material and tools… (${secs} s)`
        : st.state === "fixing" ? `Fusion finished with ${st.problems} problem(s): the AI is working on them in Fusion… (${secs} s)`
        : st.state === "running" ? `Fusion is working on the part… (${secs} s)`
        : secs > FUSION_PICKUP_S ? `Fusion has not taken the part after ${secs} s. Is Fusion open with the TealCam add-in running?`
        : `The STEP file is waiting for Fusion… (${secs} s)`;
      if (st.state === "waiting" && secs > FUSION_PICKUP_S && !slow && onSlow) { slow = true; box.append(onSlow()); }
      if (cancelled && st.state === "waiting") return { state: "cancelled" };
      await new Promise((ok) => setTimeout(ok, 2000));
    }
  } finally { cancel.remove(); }
  return st;
}

async function camFusionFlow(root, ctx) {
  const box = el("div", { class: "fz-body", role: "status", "aria-live": "polite" });
  root.replaceChildren(el("header", { class: "mstep-head" }, camStepPicker(),
    el("div", { class: "mstep-title" }, el("h3", { text: ctx.it.name }), el("p", { text: "Machining in Autodesk Fusion" }))), box);
  const line = (text, cls) => box.append(el("p", { class: cls || "", text }));
  const fallback = () => {
    const b = el("button", { type: "button", class: "btn secondary small", text: "Plan without Fusion (shop database)",
      title: "The app plans the machining from its own machines, tools and cutting data, as a fallback while Fusion is not available" });
    b.addEventListener("click", () => { CAM_STEP.root = null; camStepProgram(root.parentNode, ctx.rid, ctx.it); });
    return el("div", { class: "fz-fallback" }, el("p", { class: "hint", text: "Fusion is not answering. You can wait, or plan it with the app's database instead." }), b);
  };
  try {
    let name = ctx.fresh ? null : ctx.name;
    if (!name) {
      box.replaceChildren(el("p", { text: "Sending the part's STEP file to Fusion…" }));
      name = (await camPost({ action: "fusion_analyse", result_id: ctx.rid, part_id: ctx.it.part_id })).fusion_job;
    }
    let st = await camFusionFollow(name, box, ["recommended", "done"], fallback);
    if (st.state === "cancelled") { box.replaceChildren(); line("Cancelled: Fusion will not run this job."); box.append(fallback()); return; }
    if (st.state !== "recommended" || st.recommendation?.error) {
      box.replaceChildren(); line(`Fusion stopped: ${st.recommendation?.error || st.stopped || "no recommendation"}`, "cam-alert");
      camFusionFailures(box, st);
      const again = el("button", { type: "button", class: "btn small", text: "Send to Fusion again" });
      again.addEventListener("click", () => camFusionFlow(root, { ...ctx, fresh: true }));
      box.append(el("div", { class: "cam-actions" }, again), fallback());
      return;
    }
    const lib = await camGet("/api/cam/library");
    const choice = await new Promise((ok) => box.replaceChildren(camFusionConfig(st, lib, name, ok)));
    box.replaceChildren(el("p", { text: "Sending your configuration to Fusion…" }));
    const build = (await camPost({ action: "fusion_confirm", name, choice })).fusion_job;
    st = await camFusionFollow(build, box, ["done"], fallback);
    box.replaceChildren();
    if (st.state !== "done") { line("Cancelled: Fusion will not run this job."); return; }
    if (st.stopped) line(`Fusion stopped: ${st.stopped}`, "cam-alert");
    if (st.agent) {
      const said = { fixed: "fixed problems and posted the program again", unchanged: "changed nothing", gave_up: "gave up: a person takes over",
                     failed: "could not run" }[st.agent.status] || st.agent.status;
      line(`AI in Fusion ${said}${st.agent.summary ? ": " + st.agent.summary : ""}`, st.agent.status === "fixed" ? "" : "cam-alert");
      const acts = (st.agent.actions || []).filter((a) => !["done", "give_up"].includes(a.tool));
      if (acts.length) box.append(el("details", {}, el("summary", { text: `What the AI did in Fusion (${acts.length} call(s))` }),
        el("ul", {}, acts.map((a) => el("li", { text: `${a.tool}${a.why ? " – " + a.why : ""}${a.result && (a.result.refused || a.result.error) ? " (" + (a.result.refused || a.result.error) + ")" : ""}` })))));
    }
    camFusionFailures(box, st);
    if (st.version) {
      line(`Fusion machined it with your configuration. The G-code came back with ${st.check.errors} error(s) and ${st.check.warnings} warning(s) in the checks; review and approve it.`);
      const open = el("button", { type: "button", class: "btn small", text: "Open the program" });
      open.addEventListener("click", () => { CAM_STEP.root = null; camStepProgram(root.parentNode, ctx.rid, ctx.it); });
      box.append(open);
    }
  } catch (error) { line(error.message, "cam-alert"); box.append(fallback()); }
}

function camFusionFailures(box, st) {
  const list = (title, items, text) => {
    if (!items || !items.length) return;
    box.append(el("p", { class: "cam-alert", text: title }), el("ul", {}, items.map((x) => el("li", { text: text(x) }))));
  };
  list(`${(st.failed || []).length} step(s) Fusion refused:`, st.failed, (x) => `${x.step}${x.error ? ": " + x.error.trim().split("\n").pop() : ""}`);
  list(`${(st.skipped || []).length} operation(s) not sent to Fusion:`, st.skipped, (x) => `${x.title}: ${x.why}`);
  list(`Fusion's messages on ${(st.op_messages || []).length} operation(s):`, st.op_messages, (x) => `${x.op} (${x.level}): ${x.text}`);
  list("Operations without a valid toolpath:", st.bad_ops, (x) => x);
}

// ---- the configuration screen: everything Fusion offered, the AI's recommendation marked, the person's choice; nothing runs until Confirm
const fmt = (v, unit = "") => v === null || v === undefined || v === "" ? "–" : `${Math.round(v * 100) / 100}${unit}`;
function camFusionConfig(st, lib, name, onConfirm) {
  const rec = st.recommendation || {}, why = rec.reasons || {}, cat = st.catalog || {}, part = st.features || {};
  const pool = rec.pool || [];
  const chosen = { fusion_machine_url: rec.fusion_machine_url || "", machine_id: rec.machine_id, material_id: rec.material_id,
                   stock_material: rec.stock_material || "", stock_box: rec.stock_box ? [...rec.stock_box] : null, tools: { ...(rec.tools || {}) } };
  const section = (title, hint, ...kids) => el("section", { class: "fz-sec" }, el("h4", { text: title }), hint ? el("p", { class: "hint", text: hint }) : null, ...kids);
  const recTag = () => el("span", { class: "cam-chip ok", text: "Recommended" });
  const changed = () => { summary(); preview(); };

  // part
  const holes = (part.holes || []).length;
  const partSec = section("The part, as Fusion read it", null,
    el("p", { text: `${(part.size || []).map((v) => fmt(v)).join(" × ")} mm · ${holes} hole(s)${part.turned ? ` · turned about ${part.turned.axis.toUpperCase()}` : ""}`
      + `${part.inside_corner_min_radius ? ` · smallest inside corner R${fmt(part.inside_corner_min_radius)}` : ""}` }),
    rec.notes?.length ? el("ul", { class: "cam-alert" }, rec.notes.map((n) => el("li", { text: n }))) : null);

  // machine: Fusion's machine library; the limits from the shop's machine of the same kind
  const machines = cat.machines || [];
  const mCards = el("div", { class: "fz-cards", role: "radiogroup", "aria-label": "Fusion machine" },
    ...[...machines, { url: "", vendor: "No Fusion machine", model: "", description: "The generic post-processor" }].map((m) => {
      const input = el("input", { type: "radio", name: `fzm-${name}`, value: m.url, checked: (chosen.fusion_machine_url || "") === m.url });
      input.addEventListener("change", () => { chosen.fusion_machine_url = m.url; changed(); });
      return el("label", { class: `fz-card${m.url && m.url === rec.fusion_machine_url ? " is-rec" : ""}` }, input,
        el("b", { text: `${m.vendor || ""} ${m.model || ""}`.trim() || m.url }), m.url && m.url === rec.fusion_machine_url ? recTag() : null,
        el("small", { text: [m.description, m.url ? (m.has_post ? "post-processor ✓" : "no post-processor") : "", m.url ? (m.has_simulation_model ? "simulation model ✓" : "") : ""].filter(Boolean).join(" · ") }));
    }));
  const limitSel = el("select", { "aria-label": "Speed and feed limits" }, lib.machines.map((m) => el("option", { value: m.id, text: `${m.name}` })));
  limitSel.value = chosen.machine_id;
  const limits = el("p", { class: "hint" });
  const showLimits = () => {
    const m = lib.machines.find((x) => x.id === limitSel.value) || {};
    const tr = m.travel || {};
    limits.textContent = `${m.kind || ""}: ${fmt(m.min_rpm)}–${fmt(m.max_rpm)} rpm, feed up to ${fmt(m.max_feed)} mm/min, travel X ${fmt(tr.x)} Y ${fmt(tr.y)} Z ${fmt(tr.z)} mm, ${m.tool_change === "auto" ? "automatic tool change" : "manual tool change"}${m.canned_cycles ? ", canned cycles" : ""}.`;
  };
  limitSel.addEventListener("change", () => { chosen.machine_id = limitSel.value; showLimits(); changed(); });
  showLimits();
  const machineSec = section("Machine", machines.length ? why.machine : "Fusion's machine library lists no machines: the generic post-processor is used.", mCards,
    el("label", { class: "fz-row" }, el("span", { text: "Speed, feed and travel limits from" }), limitSel), limits);

  // material + stock
  const matSel = el("select", { "aria-label": "Material" }, lib.materials.map((m) => el("option", { value: m.id, text: `${m.name} (ISO ${m.iso_group})` })));
  matSel.value = chosen.material_id;
  matSel.addEventListener("change", () => { chosen.material_id = matSel.value; changed(); });
  const smSel = el("select", { "aria-label": "Fusion stock material" }, [["", "(not set in Fusion)"], ...(cat.materials || []).map((m) => [m, m])].map(([v, x]) => el("option", { value: v, text: x })));
  smSel.value = chosen.stock_material;
  smSel.addEventListener("change", () => { chosen.stock_material = smSel.value; changed(); });
  const box = chosen.stock_box ? ["Length", "Width", "Height"].map((label, i) => {
    const x = el("input", { type: "number", min: "0.1", step: "0.1", value: String(chosen.stock_box[i]), "aria-label": `Stock ${label.toLowerCase()} in mm`, class: "fz-num" });
    x.addEventListener("change", () => { chosen.stock_box[i] = Number(x.value); changed(); });
    return el("label", { class: "fz-dim" }, el("span", { text: label }), x, el("small", { text: "mm" }));
  }) : [];
  const materialSec = section("Material and stock", why.material,
    el("label", { class: "fz-row" }, el("span", { text: "Material (cutting data)" }), matSel),
    el("label", { class: "fz-row" }, el("span", { text: "Fusion stock material" }), smSel),
    box.length ? el("div", { class: "fz-dims", role: "group", "aria-label": "Raw stock size" }, ...box) : el("p", { class: "hint", text: "A turned part: the stock is a bar with Fusion's allowances." }),
    el("p", { class: "hint", text: "The stock size, the material Fusion shows and the cutting data are set separately: the speeds and feeds come from the material's cutting data in the app's database." }));

  // tools: face / rough / finish from the pool (Fusion's first); the rest (drills, taps, spot drills) follow from the plan
  const mills = pool.filter((x) => ["end_mill", "face_mill"].includes(x.type));
  const spec = (x) => x ? `${x.type === "face_mill" ? "face mill" : "end mill"} D${fmt(x.diameter)} · ${x.flutes || "?"} flutes · cuts ${fmt(x.flute_length)} mm · ${fmt(x.overall_length)} mm long`
    + `${x.holder ? ` · ${x.holder}` : ""} · ${x.source === "fusion" ? "Fusion library" : "app database"}` : "";
  const toolRows = ["face", "rough", "finish"].map((role) => {
    const sel = el("select", { "aria-label": `${role} tool` }, mills.map((x) => el("option", { value: x.id, text: `${x.name}${x.source === "fusion" ? "" : " (database)"}` })));
    sel.value = chosen.tools[role] || "";
    const info = el("small", { class: "fz-spec" });
    const show = () => { info.textContent = spec(mills.find((x) => x.id === sel.value)) + (sel.value === (rec.tools || {})[role] ? " · recommended" : ""); };
    sel.addEventListener("change", () => { chosen.tools[role] = sel.value; show(); changed(); });
    show();
    return el("label", { class: "fz-row" }, el("span", { text: { face: "Facing", rough: "Roughing", finish: "Finishing" }[role] }), sel, info);
  });
  const fromWhere = { fusion: "All tools come from Fusion's tool libraries.", "fusion + database": "Fusion's tools first; tool types Fusion's libraries do not have come from the app's database.",
                      database: "Fusion listed no usable tools: the app's database tools are used (Fusion makes them from their sizes)." }[rec.tool_source] || "";
  const toolSec = section("Cutting tools", `${why.tools || ""} ${fromWhere}`.trim(), ...(mills.length ? toolRows : [el("p", { class: "hint", text: "A turned part: Fusion's turning tools are chosen by the plan." })]));

  // operations preview + summary
  const opsBox = el("div", { class: "fz-ops", "aria-live": "polite" });
  let seq = 0;
  async function preview() {
    const my = ++seq;
    opsBox.replaceChildren(el("p", { class: "hint", text: "Working out the operations…" }));
    try {
      const out = (await camPost({ action: "fusion_preview", name, choice: payload() })).preview;
      if (my !== seq) return;
      const pick = pool.reduce((m, x) => (m[x.id] = x, m), {});
      opsBox.replaceChildren(el("table", { class: "fz-table" },
        el("thead", {}, el("tr", {}, ["Setup", "Operation", "Tool", "Speed", "Feed"].map((h) => el("th", { scope: "col", text: h })))),
        el("tbody", {}, out.ops.map((o) => el("tr", {}, el("td", { text: String(o.setup) }), el("td", { text: o.title }),
          el("td", { text: `${o.tool}${pick[o.tool_id]?.source === "database" ? " (database)" : ""}` }), el("td", { text: `${fmt(o.rpm)} rpm` }), el("td", { text: `${fmt(o.feed)} mm/min` }))))),
        ...(out.warnings || []).map((w) => el("p", { class: "cam-alert", text: w })));
      opsSum.textContent = `${out.ops.length} operation(s) in ${new Set(out.ops.map((o) => o.setup)).size} setup(s)`;
      go.disabled = false;
    } catch (e) { if (my === seq) { opsBox.replaceChildren(el("p", { class: "cam-alert", role: "alert", text: e.message })); go.disabled = true; } }
  }
  const opsSec = section("Machining operations", "What Fusion will make with this configuration: the operations, their tools and the speeds and feeds from the cutting data.", opsBox);
  const sum = el("dl", { class: "fz-summary" });
  const opsSum = el("dd", { text: "–" });
  function summary() {
    const m = machines.find((x) => x.url === chosen.fusion_machine_url);
    const mat = lib.materials.find((x) => x.id === chosen.material_id);
    const tl = ["face", "rough", "finish"].map((r) => mills.find((x) => x.id === chosen.tools[r])?.name).filter(Boolean);
    sum.replaceChildren(
      el("dt", { text: "Machine" }), el("dd", { text: m ? `${m.vendor || ""} ${m.model || ""}`.trim() : "Generic post-processor" }),
      el("dt", { text: "Material" }), el("dd", { text: `${mat?.name || chosen.material_id}${chosen.stock_material ? ` (Fusion: ${chosen.stock_material})` : ""}` }),
      el("dt", { text: "Stock" }), el("dd", { text: chosen.stock_box ? `${chosen.stock_box.map((v) => fmt(v)).join(" × ")} mm` : "Fusion's allowances" }),
      el("dt", { text: "Tools" }), el("dd", { text: tl.join(", ") || "Chosen by the plan" }),
      el("dt", { text: "Operations" }), opsSum);
  }
  const payload = () => ({ ...chosen, fusion_machine_url: chosen.fusion_machine_url || null, stock_material: chosen.stock_material || null,
                           tools: Object.fromEntries(Object.entries(chosen.tools).filter(([, v]) => v)) });
  const go = el("button", { type: "button", class: "btn", text: "Confirm & Generate CAM", disabled: true });
  go.addEventListener("click", () => { go.disabled = true; onConfirm(payload()); });
  summary(); preview();
  return el("div", { class: "fz-config" }, partSec, machineSec, materialSec, toolSec, opsSec,
    section("Confirm", "Nothing runs in Fusion until you confirm. The G-code comes back for your review and approval before it is released.", sum, go));
}
