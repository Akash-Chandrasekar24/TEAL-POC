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
      .map((i) => ({ part_id: i.part_id, name: names[i.part_id] || i.name }));
  } catch { /* shown below */ }
  if (!parts.length) {
    host.replaceChildren(el("div", { class: "mstep-empty card" }, el("h3", { text: "Nothing to machine yet" }),
      el("p", { class: "hint", text: "Build a part in SolidWorks first: machining starts from the built model." }),
      el("button", { type: "button", class: "btn secondary", text: "Go to SolidWorks", onclick: () => window.studioNavigate?.(3) })));
    return;
  }
  const part = parts.find((p) => p.part_id === wanted) || parts[0];
  window.camStepSelect = null;
  CAM_STEP = { rid, part: part.part_id, parts, root: null };
  const nice = String(part.name || part.part_id).replace(/^./, (c) => c.toUpperCase());
  const root = camPanel({ id: rid, llm: null }, { part_id: part.part_id, name: nice });
  root.classList.add("cam-step");
  CAM_STEP.root = root;
  host.replaceChildren(root);
};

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
  const useFusion = window.cadSystem?.() === "fusion";                       // chosen in the header: Fusion CAM is then the main action
  const fusion = el("a", { class: useFusion ? "btn small" : "btn secondary small", title: "Job file and script for Autodesk Fusion CAM",
    href: `/api/cam/fusion?result_id=${s.r.id}&part_id=${encodeURIComponent(s.it.part_id)}&version=${p.version}`, text: "Fusion job" });
  const send = !useFusion ? null : el("button", { type: "button", class: "btn small", title: "Fusion reads the part and the AI recommends machine, material and tools; after you confirm, Fusion machines it and posts the code", text: "Analyse in Fusion" });
  const fstatus = el("div", { class: "cam-fusion", role: "status", "aria-live": "polite" });
  if (send) send.addEventListener("click", () => camFusionRun(root, s, p, send, fstatus));
  return el("header", { class: "mstep-head" }, picker,
    el("div", { class: "mstep-title" }, el("h3", { text: s.it.name }),
      el("p", { text: `${p.material.name} · ${p.machine.name} · ${p.process === "lathe" ? "turning" : "3-axis milling"} · ${(p.setups || []).length} setup(s), ${(p.tools || []).length} tools` })),
    el("span", { class: `cam-chip ${approved ? "ok" : "todo"}`, text: approved ? `Approved by ${p.approved_by}` : "Not approved yet" }),
    el("div", { class: "cam-actions" }, again, ...(useFusion ? [send, fusion, dl] : [dl, fusion])), fstatus);
}

// Machining in Fusion, in two steps with the person in between:
// 1. Analyse in Fusion: Fusion reads the part and lists its machines, tools and materials; the agent recommends machine, material and
//    tools (each with its reason). 2. The person confirms or changes the recommendation; Fusion builds the job with exactly those
//    choices, posts it, the agent fixes what Fusion reports; the program comes back as a new version.
const FUSION_PICKUP_S = 90;                                                   // no pick-up by then: say why it may be waiting
async function camFusionFollow(name, box, until) {
  let cancelled = false;
  const state = el("p", { text: "Waiting for Fusion…" });
  const cancel = el("button", { type: "button", class: "btn secondary small", text: "Cancel" });
  cancel.addEventListener("click", async () => {
    cancelled = true; cancel.disabled = true;
    try { await camPost({ action: "fusion_cancel", name }); } catch (e) { box.append(el("p", { class: "cam-alert", text: e.message })); }
  });
  box.replaceChildren(state, cancel);
  const t0 = Date.now();
  let st = { state: "waiting" };
  try {
    while (![...until, "cancelled"].includes(st.state)) {
      await new Promise((ok) => setTimeout(ok, 2000));
      st = await camGet(`/api/cam/fusion_status?name=${encodeURIComponent(name)}`);
      const secs = Math.round((Date.now() - t0) / 1000);
      state.textContent = st.state === "recommending" ? `Fusion has read the part: the AI is choosing machine, material and tools… (${secs} s)`
        : st.state === "fixing" ? `Fusion finished with ${st.problems} problem(s): the AI is working on them in Fusion… (${secs} s)`
        : st.state === "running" ? `Fusion is working… (${secs} s)`
        : st.state === "waiting" && secs > FUSION_PICKUP_S ? `Fusion has not taken the job after ${secs} s: is Fusion open with the TealCam add-in running? (Cancel to stop waiting)`
        : st.state === "waiting" ? `Waiting for Fusion… (${secs} s)` : state.textContent;
      if (cancelled && st.state === "waiting") return { state: "cancelled" };
    }
  } finally { cancel.remove(); }
  return st;
}

function camFusionCard(s, st, onConfirm) {
  const rec = st.recommendation || {};
  const reasons = rec.reasons || {};
  const pick = (label, options, value, why) => {
    const sel = el("select", {}, options.map(([v, t]) => el("option", { value: v, text: t })));
    sel.value = value ?? "";
    return [el("label", { class: "cam-rec-row" }, el("span", { text: label }), sel, why ? el("small", { class: "cam-hint", text: why }) : null), sel];
  };
  const part = st.features || {};
  const holes = (part.holes || []).length;
  const head = el("p", { text: `Fusion read the part: ${(part.size || []).map((v) => Math.round(v * 10) / 10).join(" x ")} mm, ${holes} hole(s)`
    + (part.turned ? `, turned about ${part.turned.axis.toUpperCase()}` : "") + `. ${rec.source === "ai" ? "The AI recommends" : "The rules recommend"}:` });
  const [mRow, mSel] = pick("Machine", s.lib.machines.map((m) => [m.id, `${m.name} (${m.kind})`]), rec.machine_id, reasons.machine);
  const [matRow, matSel] = pick("Material", s.lib.materials.map((m) => [m.id, `${m.name} (ISO ${m.iso_group})`]), rec.material_id, reasons.material);
  const mills = s.lib.tools.filter((t) => ["end_mill", "face_mill"].includes(t.type)).map((t) => [t.id, t.name]);
  const roles = ["face", "rough", "finish"].map((r) => pick(`${r[0].toUpperCase()}${r.slice(1)} tool`, [["", "(the rules choose)"], ...mills], (rec.tools || {})[r], r === "rough" ? reasons.tools : ""));
  const cat = st.catalog || {};
  const [fmRow, fmSel] = pick("Fusion machine", [["", "(none: the generic post)"], ...(cat.machines || []).map((m) => [m.url, `${m.vendor || ""} ${m.model || ""}`.trim() || m.url])], rec.fusion_machine_url, "");
  const [smRow, smSel] = pick("Fusion stock material", [["", "(not set)"], ...(cat.materials || []).map((m) => [m, m])], rec.stock_material, reasons.fusion);
  const notes = (rec.notes || []).length ? el("ul", { class: "cam-alert" }, rec.notes.map((n) => el("li", { text: n }))) : null;
  const go = el("button", { type: "button", class: "btn small", text: "Confirm and machine in Fusion" });
  go.addEventListener("click", () => {
    go.disabled = true;
    onConfirm({ machine_id: mSel.value, material_id: matSel.value, fusion_machine_url: fmSel.value || null, stock_material: smSel.value || null,
                tools: Object.fromEntries(["face", "rough", "finish"].map((r, i) => [r, roles[i][1].value]).filter(([, v]) => v)) });
  });
  return el("div", { class: "cam-rec" }, head, mRow, matRow, ...roles.map((r) => r[0]), fmRow, smRow, notes, go);
}

async function camFusionRun(root, s, p, send, box) {
  send.disabled = true;
  box.replaceChildren();
  const line = (text, cls) => box.append(el("p", { class: cls || "", text }));
  try {
    if (!s.lib) s.lib = await camGet("/api/cam/library");
    const { fusion_job: analysed } = await camPost({ action: "fusion_analyse", result_id: s.r.id, part_id: s.it.part_id });
    let st = await camFusionFollow(analysed, box, ["recommended", "done"]);
    if (st.state === "cancelled") { box.replaceChildren(); line("Cancelled: Fusion will not run this job."); return; }
    if (st.state !== "recommended") { box.replaceChildren(); line(`Fusion stopped: ${st.stopped || "no recommendation"}`, "cam-alert"); return; }
    if (st.recommendation && st.recommendation.error) { box.replaceChildren(); line(st.recommendation.error, "cam-alert"); return; }
    const choice = await new Promise((ok) => box.replaceChildren(camFusionCard(s, st, ok)));
    const { fusion_job: name } = await camPost({ action: "fusion_confirm", name: analysed, choice });
    st = await camFusionFollow(name, box, ["done"]);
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
    if (st.version) {
      line(`Fusion machined it with your choices: the program came back as version ${st.version}, ${st.check.errors} error(s), ${st.check.warnings} warning(s) in the checks.`);
      const open = el("button", { type: "button", class: "btn small", text: `Show version ${st.version}` });
      open.addEventListener("click", () => { CAM_STEP.root = null; window.camStepOpen(root.parentNode); });
      box.append(open);
    }
    const list = (title, items, text) => {
      if (!items || !items.length) return;
      box.append(el("p", { class: "cam-alert", text: title }), el("ul", {}, items.map((x) => el("li", { text: text(x) }))));
    };
    list(`${(st.failed || []).length} step(s) Fusion refused:`, st.failed, (x) => `${x.step}${x.error ? ": " + x.error.trim().split("\n").pop() : ""}`);
    list(`${(st.skipped || []).length} operation(s) not sent to Fusion:`, st.skipped, (x) => `${x.title}: ${x.why}`);
    list(`Fusion's messages on ${(st.op_messages || []).length} operation(s):`, st.op_messages, (x) => `${x.op} (${x.level}): ${x.text}`);
    list("Operations without a valid toolpath:", st.bad_ops, (x) => x);
  } catch (error) { line(error.message, "cam-alert"); }
  finally { send.disabled = false; }
}
