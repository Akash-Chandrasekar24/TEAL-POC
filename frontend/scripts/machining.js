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
  const send = !useFusion ? null : el("button", { type: "button", class: "btn small", title: "Fusion plans this part with the material and machine chosen here (setups, tools, speeds), builds the toolpaths and posts the code", text: "Plan in Fusion" });
  const fstatus = el("div", { class: "cam-fusion", role: "status", "aria-live": "polite" });
  if (send) send.addEventListener("click", () => camFusionRun(root, s, p, send, fstatus));
  return el("header", { class: "mstep-head" }, picker,
    el("div", { class: "mstep-title" }, el("h3", { text: s.it.name }),
      el("p", { text: `${p.material.name} · ${p.machine.name} · ${p.process === "lathe" ? "turning" : "3-axis milling"} · ${(p.setups || []).length} setup(s), ${(p.tools || []).length} tools` })),
    el("span", { class: `cam-chip ${approved ? "ok" : "todo"}`, text: approved ? `Approved by ${p.approved_by}` : "Not approved yet" }),
    el("div", { class: "cam-actions" }, again, ...(useFusion ? [send, fusion, dl] : [dl, fusion])), fstatus);
}

// Send to Fusion: push the job, follow it (waiting -> running -> done), then show what came back: the posted program as a new
// version with its check counts, every step Fusion refused (by name), the operations not sent, and Fusion's own warnings.
const FUSION_PICKUP_S = 90;                                                   // no pick-up by then: say why it may be waiting
async function camFusionRun(root, s, p, send, box) {
  send.disabled = true;
  box.replaceChildren();
  let name = null, cancelled = false;
  const line = (text, cls) => box.append(el("p", { class: cls || "", text }));
  const cancel = el("button", { type: "button", class: "btn secondary small", text: "Cancel" });
  cancel.addEventListener("click", async () => {
    cancelled = true; cancel.disabled = true;
    if (name) { try { await camPost({ action: "fusion_cancel", name }); } catch (e) { line(e.message, "cam-alert"); } }
  });
  try {
    ({ fusion_job: name } = await camPost({ action: "fusion_plan", result_id: s.r.id, part_id: s.it.part_id,   // Fusion plans it
                                            material_id: p.material.id, machine_id: p.machine.id }));
    const state = el("p", { text: "Waiting for Fusion…" });
    box.append(state, cancel);
    const t0 = Date.now();
    let st = { state: "waiting" };
    while (!["done", "cancelled"].includes(st.state)) {
      await new Promise((ok) => setTimeout(ok, 2000));
      st = await camGet(`/api/cam/fusion_status?name=${encodeURIComponent(name)}`);
      const secs = Math.round((Date.now() - t0) / 1000);
      state.textContent = st.state === "fixing" ? `Fusion finished with ${st.problems} problem(s): the AI is working on them in Fusion… (${secs} s)`
        : st.state === "running" ? `Fusion is working… (${secs} s)`
        : st.state === "waiting" && secs > FUSION_PICKUP_S ? `Fusion has not taken the job after ${secs} s: is Fusion open with the TealCam add-in running? (Cancel to stop waiting)`
        : st.state === "waiting" ? `Waiting for Fusion… (${secs} s)` : state.textContent;
      if (cancelled && st.state === "waiting") break;
    }
    cancel.remove();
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
      line(`Fusion planned and posted the program: it came back as version ${st.version}, ${st.check.errors} error(s), ${st.check.warnings} warning(s) in the checks.`);
      const open = el("button", { type: "button", class: "btn small", text: `Show version ${st.version}` });
      open.addEventListener("click", () => { CAM_STEP.root = null; window.camStepOpen(root.parentNode); });
      box.append(open);
    }
    const list = (title, items, text) => {
      if (!items.length) return;
      box.append(el("p", { class: "cam-alert", text: title }), el("ul", {}, items.map((x) => el("li", { text: text(x) }))));
    };
    list(`${st.failed.length} step(s) Fusion refused:`, st.failed, (x) => `${x.step}${x.error ? ": " + x.error.trim().split("\n").pop() : ""}`);
    list(`${st.skipped.length} operation(s) not sent to Fusion:`, st.skipped, (x) => `${x.title}: ${x.why}`);
    list(`Fusion's messages on ${st.op_messages.length} operation(s):`, st.op_messages, (x) => `${x.op} (${x.level}): ${x.text}`);
    if (st.bad_ops.length) list("Operations without a valid toolpath:", st.bad_ops, (x) => x);
  } catch (error) { cancel.remove(); line(error.message, "cam-alert"); }
  finally { send.disabled = false; }
}
