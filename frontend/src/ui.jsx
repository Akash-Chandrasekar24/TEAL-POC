import React, { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { createRoot } from "react-dom/client";

// The app shell: a sidebar (workflow + workspace pages), a top bar, and the pages. The workflow pages host the drawing workspace's
// panels (moved into their slots, as before: every gate and human pause is unchanged); History, Programs, Library and System are views
// of their own. The page is in ?view= (shareable), the open drawing in #<id>.
const FLOW = [
  { id: 1, key: "upload", label: "Upload", icon: "upload" },
  { id: 2, key: "review", label: "Review", icon: "ruler" },
  { id: 3, key: "build", label: "Build", icon: "box" },
  { id: 4, key: "machining", label: "Machining", icon: "cog" },
];
const SPACES = [
  { key: "history", label: "History", icon: "history" },
  { key: "programs", label: "Programs", icon: "code" },
  { key: "library", label: "Library", icon: "layers" },
  { key: "system", label: "System", icon: "pulse" },
];
const CADS = { solidworks: "SolidWorks", fusion: "Autodesk Fusion" };
const THEMES = ["light", "dark"];                                     // light is the default; the choice is remembered
const stored = (k, ok, fallback) => { try { const v = localStorage.getItem(k); return ok(v) ? v : fallback; } catch (e) { return fallback; } };
const keep = (k, v) => { try { localStorage.setItem(k, v); } catch (e) { /* private window: lasts for this visit */ } };
const viewFromUrl = () => { const v = new URLSearchParams(location.search).get("view"); return [...FLOW.map((f) => f.key), ...SPACES.map((s) => s.key)].includes(v) ? v : null; };

// ---- icons: one outlined set (24 grid, 1.75 stroke), decorative unless labelled
const PATHS = {
  upload: <><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><path d="m17 8-5-5-5 5"/><path d="M12 3v12"/></>,
  ruler: <><path d="M21.3 15.3a2.4 2.4 0 0 1 0 3.4l-2.6 2.6a2.4 2.4 0 0 1-3.4 0L2.7 8.7a2.4 2.4 0 0 1 0-3.4l2.6-2.6a2.4 2.4 0 0 1 3.4 0Z"/><path d="m14.5 12.5 2-2"/><path d="m11.5 9.5 2-2"/><path d="m8.5 6.5 2-2"/><path d="m17.5 15.5 2-2"/></>,
  box: <><path d="M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16Z"/><path d="m3.3 7 8.7 5 8.7-5"/><path d="M12 22V12"/></>,
  cog: <><circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="2"/><path d="M12 2v2M12 20v2M2 12h2M20 12h2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></>,
  history: <><path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/><path d="M12 7v5l4 2"/></>,
  code: <><path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><path d="m10 13-2 2 2 2"/><path d="m14 17 2-2-2-2"/></>,
  layers: <><path d="m12.83 2.18a2 2 0 0 0-1.66 0L2.6 6.08a1 1 0 0 0 0 1.83l8.58 3.91a2 2 0 0 0 1.66 0l8.58-3.9a1 1 0 0 0 0-1.83Z"/><path d="m22 17.65-9.17 4.16a2 2 0 0 1-1.66 0L2 17.65"/><path d="m22 12.65-9.17 4.16a2 2 0 0 1-1.66 0L2 12.65"/></>,
  pulse: <path d="M22 12h-4l-3 9L9 3l-3 9H2"/>,
  plus: <><path d="M12 5v14"/><path d="M5 12h14"/></>,
  lock: <><rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/></>,
  check: <path d="M20 6 9 17l-5-5"/>,
  sun: <><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></>,
  moon: <path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/>,
  panel: <><rect x="3" y="3" width="18" height="18" rx="2"/><path d="M9 3v18"/></>,
  spark: <><path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9Z"/><path d="M19 17v4M17 19h4"/></>,
  search: <><circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3"/></>,
  arrow: <path d="M5 12h14M13 6l6 6-6 6"/>,
  back: <path d="M19 12H5M11 18l-6-6 6-6"/>,
  refresh: <><path d="M21 12a9 9 0 0 1-15.5 6.2L3 16"/><path d="M3 12A9 9 0 0 1 18.5 5.8L21 8"/><path d="M21 3v5h-5M3 21v-5h5"/></>,
};
const Icon = ({ name, label }) => <svg className="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round"
  strokeLinejoin="round" aria-hidden={label ? undefined : "true"} role={label ? "img" : undefined} aria-label={label}>{PATHS[name]}</svg>;

// ---- engineering art: decorative (aria-hidden), drawn in the theme's tokens; with reduced motion it stands still, fully drawn
// A drawing that draws itself: a plate in front view, its holes, centre lines, then its dimensions.
function Blueprint() {
  return <svg className="bp" viewBox="0 0 320 150" aria-hidden="true" focusable="false">
    <g className="bp-geo">
      <path className="bp-l" style={{ "--d": "0s", "--len": 620 }} d="M60 40 H200 L230 60 V110 H60 Z"/>
      <circle className="bp-l" style={{ "--d": ".9s", "--len": 120 }} cx="100" cy="75" r="18"/>
      <circle className="bp-l" style={{ "--d": "1.2s", "--len": 60 }} cx="170" cy="62" r="8"/>
      <circle className="bp-l" style={{ "--d": "1.35s", "--len": 60 }} cx="170" cy="92" r="8"/>
    </g>
    <g className="bp-centre">
      <path className="bp-l" style={{ "--d": "1.6s", "--len": 110 }} d="M74 75 H126 M100 49 V101"/>
      <path className="bp-l" style={{ "--d": "1.75s", "--len": 60 }} d="M170 50 V104"/>
    </g>
    <g className="bp-dim">
      <path className="bp-l" style={{ "--d": "2s", "--len": 200 }} d="M60 124 H230 M60 118 V130 M230 118 V130"/>
      <path className="bp-l" style={{ "--d": "2.2s", "--len": 100 }} d="M248 40 V110 M242 40 H254 M242 110 H254"/>
      <path className="bp-l" style={{ "--d": "2.35s", "--len": 60 }} d="M113 62 L140 36 H160"/>
      <text className="bp-t" style={{ "--d": "2.5s" }} x="135" y="142">170</text>
      <text className="bp-t" style={{ "--d": "2.6s" }} x="258" y="79">70</text>
      <text className="bp-t" style={{ "--d": "2.7s" }} x="142" y="31">Ø36</text>
    </g>
  </svg>;
}

// A bolt, washer and nut in side view: the empty states.
function BoltArt() {
  return <svg className="bolt-art" viewBox="0 0 120 84" aria-hidden="true" focusable="false">
    <path className="ba-axis" d="M8 42 H114"/>
    <path className="ba-head" d="M18 18 H42 V66 H18 Z M18 30 H42 M18 54 H42"/>
    <path className="ba-shank" d="M42 34 H104 V50 H42"/>
    <path className="ba-thread" d="M62 34 L66 50 M70 34 L74 50 M78 34 L82 50 M86 34 L90 50 M94 34 L98 50"/>
    <path className="ba-washer" d="M70 24 H75 V60 H70 Z"/>
    <path className="ba-nut" d="M75 20 H93 V64 H75 Z M75 32 H93 M75 52 H93"/>
  </svg>;
}

// The loading screen: a production line. Parts ride a conveyor (drawing -> gear -> nut and bolt -> wrench -> factory), looping
// seamlessly; each part bobs as it rides. Decorative: hidden from screen readers; with reduced motion it is a still row.
const PARTS = ["📐", "⚙️", "🔩", "🔧", "🏭"];
function Conveyor() {
  return <div className="conveyor" aria-hidden="true">
    <div className="cv-track"><div className="cv-items">{[...PARTS, ...PARTS].map((p, i) =>
      <span key={i} className="cv-item" style={{ "--i": i }}><span className="cv-emoji">{p}</span></span>)}</div></div>
    <div className="cv-belt"><span className="cv-roller"/><span className="cv-roller"/></div>
  </div>;
}

// The small version for "Loading…" rows: three parts in a wave.
function PartsWave() {
  return <span className="parts-wave" aria-hidden="true">{["🔩", "⚙️", "🔧"].map((p, i) => <span key={p} style={{ "--i": i }}>{p}</span>)}</span>;
}

function DropArt() {                                                          // the self-drawing drawing, inside the upload drop zone
  const [host, setHost] = useState(null);
  useLayoutEffect(() => { setHost(document.querySelector("#drop")); }, []);
  return host ? createPortal(<div className="drop-art"><Blueprint/></div>, host) : null;
}

const when = (seconds) => {
  if (!seconds) return "";
  const d = Date.now() / 1000 - seconds;
  if (d < 60) return "just now";
  if (d < 3600) return `${Math.round(d / 60)} min ago`;
  if (d < 86400) return `${Math.round(d / 3600)} h ago`;
  if (d < 86400 * 7) return `${Math.round(d / 86400)} d ago`;
  return new Date(seconds * 1000).toLocaleDateString();
};
const getJson = async (url) => { const r = await fetch(url); const j = await r.json(); if (!r.ok) throw new Error(j.error || r.statusText); return j; };
const Tag = ({ tone = "neutral", children }) => <span className={`tag tag-${tone}`}>{children}</span>;

function useLoad(url, deps) {
  const [state, setState] = useState({ loading: true, data: null, error: "" });
  const reload = () => { setState((s) => ({ ...s, loading: true, error: "" })); getJson(url).then((data) => setState({ loading: false, data, error: "" }))
    .catch((e) => setState({ loading: false, data: null, error: e.message })); };
  useEffect(reload, deps);
  return [state, reload];
}

function Empty({ icon, title, children }) {
  return <div className="empty-state"><BoltArt/><h3>{title}</h3>{children && <p>{children}</p>}</div>;
}

function ViewHead({ title, text, actions }) {
  return <div className="view-head"><div><h1>{title}</h1>{text && <p>{text}</p>}</div>{actions && <div className="view-actions">{actions}</div>}</div>;
}

function Loading({ state, children }) {
  if (state.loading && !state.data) return <div className="loading-row" role="status"><PartsWave/> Loading…</div>;
  if (state.error) return <div className="notice notice-bad" role="alert">{state.error}</div>;
  return children;
}

// ---- History: every drawing read, newest first
function HistoryView({ openDrawing }) {
  const [state, reload] = useLoad("/api/results", []);
  const [q, setQ] = useState("");
  const rows = (state.data?.results || []).filter((r) => !q || r.name.toLowerCase().includes(q.toLowerCase()) || r.id.includes(q.toLowerCase()));
  return <section className="view">
    <ViewHead title="History" text="Every drawing read here, newest first. Open one to continue its review, build or machining."
      actions={<button type="button" className="btn-ghost" onClick={reload}><Icon name="refresh"/> Refresh</button>}/>
    <label className="search-field"><Icon name="search"/><span className="sr-only">Search drawings</span>
      <input type="search" placeholder="Search by file name or id" value={q} onChange={(e) => setQ(e.target.value)}/></label>
    <Loading state={state}>
      {rows.length === 0 ? <Empty icon="history" title={q ? "No drawing matches" : "No drawings yet"}>{q ? "Try another name." : "Upload a drawing to start."}</Empty> :
      <div className="grid-table" role="table" aria-label="Drawings">
        <div className="gt-row gt-head" role="row"><span role="columnheader">Drawing</span><span role="columnheader">Pages</span>
          <span role="columnheader">Readings</span><span role="columnheader">Status</span><span role="columnheader">Saved</span><span/></div>
        {rows.map((r) => <div className="gt-row" role="row" key={r.id}>
          <span role="cell" className="gt-main"><b>{r.name}</b><code>{r.id}</code></span>
          <span role="cell" className="mono">{r.pages}</span><span role="cell" className="mono">{r.readings}</span>
          <span role="cell"><Tag tone={r.status === "complete" || r.status === "read" ? "ok" : "warn"}>{r.status}</Tag></span>
          <span role="cell" className="muted" title={new Date(r.saved * 1000).toLocaleString()}>{when(r.saved)}</span>
          <span role="cell"><button type="button" className="btn-row" onClick={() => openDrawing(r.id)}>Open <Icon name="arrow"/></button></span>
        </div>)}
      </div>}
    </Loading>
  </section>;
}

// ---- Programs: every CAM program's newest version
function ProgramsView({ openProgram }) {
  const [state, reload] = useLoad("/api/cam/programs", []);
  const [filter, setFilter] = useState("all");
  const all = state.data?.programs || [];
  const rows = all.filter((p) => filter === "all" || p.status === filter);
  const count = (s) => all.filter((p) => p.status === s).length;
  return <section className="view">
    <ViewHead title="Programs" text="The G-code programs prepared for your parts. A draft runs nowhere until a person approves it."
      actions={<button type="button" className="btn-ghost" onClick={reload}><Icon name="refresh"/> Refresh</button>}/>
    <div className="segmented" role="group" aria-label="Show programs">
      {[["all", `All ${all.length}`], ["draft", `Drafts ${count("draft")}`], ["approved", `Approved ${count("approved")}`]].map(([k, t]) =>
        <button key={k} type="button" aria-pressed={filter === k} onClick={() => setFilter(k)}>{t}</button>)}
    </div>
    <Loading state={state}>
      {rows.length === 0 ? <Empty icon="code" title="No programs here">Prepare machining for a built part to create one.</Empty> :
      <div className="grid-table programs" role="table" aria-label="Programs">
        <div className="gt-row gt-head" role="row"><span role="columnheader">Part · drawing</span><span role="columnheader">Version</span>
          <span role="columnheader">Status</span><span role="columnheader">Machine · material</span><span role="columnheader">By</span><span role="columnheader">Saved</span><span/></div>
        {rows.map((p) => <div className="gt-row" role="row" key={`${p.result_id}-${p.part_id}`}>
          <span role="cell" className="gt-main"><b>{p.part_id}</b><small>{p.drawing}</small></span>
          <span role="cell" className="mono">v{p.version}<small className="muted"> / {p.versions}</small></span>
          <span role="cell" className="gt-main"><span><Tag tone={p.status === "approved" ? "ok" : "warn"}>{p.status}</Tag></span>{p.approved_by && <small>by {p.approved_by}</small>}</span>
          <span role="cell" className="gt-main"><span>{p.machine_id}</span><small>{p.material_id}</small></span>
          <span role="cell" className="muted">{p.author}</span>
          <span role="cell" className="muted" title={new Date(p.created * 1000).toLocaleString()}>{when(p.created)}</span>
          <span role="cell"><button type="button" className="btn-row" onClick={() => openProgram(p)}>Open <Icon name="arrow"/></button></span>
        </div>)}
      </div>}
    </Loading>
  </section>;
}

// ---- Library: what machining chooses from (read-only; tools and machines are edited in a part's machining step)
function LibraryView() {
  const [state] = useLoad("/api/cam/library", []);
  const [tab, setTab] = useState("tools");
  const lib = state.data || { machines: [], materials: [], tools: [] };
  const tables = {
    machines: [["Machine", (m) => <span className="gt-main"><b>{m.name}</b><code>{m.id}</code></span>], ["Kind", (m) => <Tag>{m.kind}</Tag>],
      ["Spindle", (m) => <span className="mono">{m.min_rpm}–{m.max_rpm} rpm</span>], ["Feed", (m) => <span className="mono">≤ {m.max_feed} mm/min</span>],
      ["Travel", (m) => <span className="mono">{Object.entries(m.travel || {}).map(([a, v]) => `${a.toUpperCase()} ${v}`).join(" · ")}</span>]],
    materials: [["Material", (m) => <span className="gt-main"><b>{m.name}</b><code>{m.id}</code></span>], ["ISO group", (m) => <Tag tone="info">{m.iso_group}</Tag>],
      ["Source", (m) => <span className="muted">{m.source}</span>]],
    tools: [["Tool", (t) => <span className="gt-main"><b>{t.name}</b><code>{t.id}</code></span>], ["Type", (t) => <Tag>{t.type.replace("_", " ")}</Tag>],
      ["Ø", (t) => <span className="mono">{t.diameter} mm</span>], ["Flute length", (t) => <span className="mono">{t.flute_length} mm</span>],
      ["Length", (t) => <span className="mono">{t.overall_length} mm</span>], ["Material", (t) => <span className="muted">{t.tool_material}</span>]],
  };
  const cols = tables[tab];
  return <section className="view">
    <ViewHead title="Library" text="The machines, materials and tools that machining plans with, and that the AI recommends from."/>
    <div className="segmented" role="tablist" aria-label="Library">
      {["tools", "machines", "materials"].map((k) => <button key={k} type="button" role="tab" aria-selected={tab === k} aria-pressed={tab === k}
        onClick={() => setTab(k)}>{k[0].toUpperCase() + k.slice(1)} <span className="count">{lib[k].length}</span></button>)}
    </div>
    <Loading state={state}>
      <div className="grid-table" role="table" aria-label={tab} style={{ "--cols": cols.length }}>
        <div className="gt-row gt-head" role="row">{cols.map(([h]) => <span role="columnheader" key={h}>{h}</span>)}</div>
        {lib[tab].map((x) => <div className="gt-row" role="row" key={x.id}>{cols.map(([h, f]) => <span role="cell" key={h}>{f(x)}</span>)}</div>)}
      </div>
    </Loading>
  </section>;
}

// ---- System: what the app is connected to
function SystemView() {
  const [state, reload] = useLoad("/api/system", []);
  const s = state.data;
  const swOk = s?.solidworks?.ready, fuOk = s?.fusion?.connected;
  const models = s ? Object.entries(s.model.providers || {}) : [];
  return <section className="view">
    <ViewHead title="System" text="SolidWorks, Autodesk Fusion and the AI model, as this computer sees them now."
      actions={<button type="button" className="btn-ghost" onClick={reload}><Icon name="refresh"/> Check again</button>}/>
    <Loading state={state}>{s && <>
      <div className="status-grid">
        <article className={`status-tile ${swOk ? "is-ok" : "is-bad"}`}><header><Icon name="box"/><h3>SolidWorks</h3><Tag tone={swOk ? "ok" : "bad"}>{swOk ? "ready" : "not ready"}</Tag></header>
          <p>{s.solidworks.version ? `${s.solidworks.version}. ` : ""}{s.solidworks.detail || (swOk ? "Attached: parts can be built." : "Open SolidWorks to build parts.")}</p></article>
        <article className={`status-tile ${fuOk ? "is-ok" : "is-warn"}`}><header><Icon name="cog"/><h3>Autodesk Fusion</h3><Tag tone={fuOk ? "ok" : "warn"}>{fuOk ? "connected" : "not connected"}</Tag></header>
          <p>{s.fusion.detail}.</p><code className="path">{s.fusion.inbox}</code></article>
        <article className={`status-tile ${models.some(([, v]) => v) ? "is-ok" : "is-bad"}`}><header><Icon name="spark"/><h3>AI model</h3><Tag tone="info">{s.model.default}</Tag></header>
          <ul className="kv">{models.map(([k, v]) => <li key={k}><span>{k}</span><b>{v ? (s.model.names[k] || "configured") : "not configured"}</b></li>)}</ul></article>
      </div>
      <h2 className="section-title">Recent Fusion jobs</h2>
      {s.fusion.jobs.length === 0 ? <Empty icon="cog" title="No Fusion jobs yet">Analyse a part in Fusion from its machining step.</Empty> :
      <div className="grid-table" role="table" aria-label="Fusion jobs">
        <div className="gt-row gt-head" role="row"><span role="columnheader">Job</span><span role="columnheader">Kind</span><span role="columnheader">State</span>
          <span role="columnheader">Result</span><span role="columnheader">When</span></div>
        {s.fusion.jobs.map((j) => <div className="gt-row" role="row" key={j.name}>
          <span role="cell" className="mono">{j.name}</span><span role="cell"><Tag>{j.mode}</Tag></span>
          <span role="cell"><Tag tone={j.state === "done" ? "ok" : j.state === "cancelled" ? "neutral" : "warn"}>{j.state}</Tag></span>
          <span role="cell" className="muted">{[j.imported && "program back", j.agent && "AI fixed"].filter(Boolean).join(" · ") || "–"}</span>
          <span role="cell" className="muted">{when(j.modified)}</span></div>)}
      </div>}
    </>}</Loading>
  </section>;
}

// ---- Upload page side panel: the four stages and the latest drawings
function UploadAside({ openDrawing, goHistory }) {
  const [state] = useLoad("/api/results", []);
  const latest = (state.data?.results || []).slice(0, 5);
  const stages = [["Read", "Views, dimensions, title block and the questions the AI has."], ["Review", "You confirm the readings; nothing is built before that."],
    ["Build", "Every part in SolidWorks, checked against the drawing."], ["Machine", "Tools, setups and G-code in Fusion, approved by you."]];
  return <aside className="upload-aside">
    <div className="stage-flow">
      <ol className="stage-track">{stages.map(([t, d], i) => <li key={t} style={{ "--i": i }}><span className="stage-no">{String(i + 1).padStart(2, "0")}</span><div><b>{t}</b><p>{d}</p></div></li>)}</ol>
    </div>
    <div className="recent">
      <div className="recent-head"><h2>Continue where you left off</h2><button type="button" className="btn-link" onClick={goHistory}>All drawings</button></div>
      {latest.length === 0 ? <p className="muted">Your drawings appear here once read.</p> :
        <ul>{latest.map((r) => <li key={r.id}><button type="button" onClick={() => openDrawing(r.id)}><span className="recent-name">{r.name}</span>
          <span className="muted">{r.pages} p · {when(r.saved)}</span></button></li>)}</ul>}
    </div>
  </aside>;
}

function App() {
  const urlView = viewFromUrl();
  const [step, setStep] = useState(urlView && FLOW.find((f) => f.key === urlView)?.id || (location.hash ? 2 : 1));
  const [space, setSpace] = useState(SPACES.find((s) => s.key === urlView) ? urlView : null);
  const [cad, setCad] = useState(() => stored("elvora.cad", (v) => CADS[v], "solidworks"));
  const [theme, setTheme] = useState(() => document.documentElement.dataset.theme === "dark" ? "dark" : "light");   // set before paint by the page's head script
  const [collapsed, setCollapsed] = useState(() => stored("elvora.sidebar", (v) => v === "1" || v === "0", "0") === "1");
  const [hasResult, setHasResult] = useState(false);
  const [phase, setPhase] = useState("");
  const [busy, setBusy] = useState(null);
  const [phaseError, setPhaseError] = useState("");
  const [reviewed, setReviewed] = useState(false);
  const [drawing, setDrawing] = useState(location.hash.slice(1));
  const [, refreshLayout] = useState(0);
  const statistics = useRef(null);
  const upload = useRef(null), extract = useRef(null), reviewChat = useRef(null), solidworks = useRef(null), machining = useRef(null);
  const building = Boolean(phase);

  function placeLegacyNodes() {
    const move = (node, host) => { if (node && host && node.parentNode !== host) host.appendChild(node); };
    document.body.dataset.step = space ? "0" : String(step);
    move(document.querySelector("#upload-panel"), upload.current);
    move(document.querySelector("#main"), extract.current);
    move(document.querySelector("#summary"), statistics.current);
    move(document.querySelector("#agent-chat"), document.querySelector("#review-conversation-slot") || reviewChat.current);
    move(document.querySelector("#solidworks-page"), solidworks.current);
  }
  useLayoutEffect(() => { placeLegacyNodes(); });
  useLayoutEffect(() => {
    window.cadSystem = () => cad; document.body.dataset.cad = cad; keep("elvora.cad", cad);
    window.dispatchEvent(new CustomEvent("cadchange", { detail: cad }));
  }, [cad]);
  useLayoutEffect(() => { document.documentElement.dataset.theme = theme; keep("elvora.theme", theme); }, [theme]);
  useLayoutEffect(() => { document.body.classList.toggle("sb-collapsed", collapsed); keep("elvora.sidebar", collapsed ? "1" : "0"); }, [collapsed]);
  useLayoutEffect(() => { if (!space && step === 4) window.camStepOpen?.(machining.current); }, [step, space]);
  useEffect(() => {                                                           // ?view= follows the page; the drawing stays in #<id>
    const view = space || FLOW.find((f) => f.id === step).key;
    const url = new URL(location.href);
    url.searchParams.set("view", view);
    history.replaceState(history.state, "", url);
    document.title = `${space ? SPACES.find((s) => s.key === space).label : FLOW.find((f) => f.id === step).label} · Elvora`;
  }, [step, space]);

  useLayoutEffect(() => {
    const onResult = (event) => {
      setHasResult(true);
      const job = event.detail?.job;
      setPhase(job?.phase || event.detail?.phase || "");                     // a newly opened drawing must not inherit another one's build state
      setPhaseError("");
      setDrawing(event.detail?.result_id || location.hash.slice(1));
      setStep((current) => current === 1 ? 2 : current);
      refreshLayout((value) => value + 1);
    };
    const onJob = (event) => {
      const job = event.detail?.job || event.detail || {};
      if (job.phase) { setPhase(job.phase); setPhaseError(""); if (job.phase === "awaiting_review") { setSpace(null); setStep(3); } }
    };
    const onProcessing = (event) => setBusy(event.detail?.busy ? event.detail : null);
    const onError = (event) => setPhaseError(event.detail?.message || "The operation could not be completed.");
    const onReviewed = (event) => setReviewed(Boolean(event.detail?.done));
    const onHash = () => { if (location.hash) { setDrawing(location.hash.slice(1)); setStep((current) => current === 1 ? 2 : current); } };
    window.addEventListener("studio:result", onResult);
    window.addEventListener("studio:job", onJob);
    window.addEventListener("studio:processing", onProcessing);
    window.addEventListener("studio:error", onError);
    window.addEventListener("studio:reviewed", onReviewed);
    window.addEventListener("hashchange", onHash);
    if (document.querySelector("#main")?.dataset.resultId) { setHasResult(true); setStep(2); placeLegacyNodes(); }
    window.studioNavigate = (page) => { setSpace(null); setStep(page); };
    return () => {
      window.removeEventListener("studio:result", onResult); window.removeEventListener("studio:job", onJob);
      window.removeEventListener("studio:processing", onProcessing); window.removeEventListener("studio:error", onError);
      window.removeEventListener("studio:reviewed", onReviewed); window.removeEventListener("hashchange", onHash);
      delete window.studioNavigate;
    };
  }, []);

  const canVisit = (id) => id === 1 || (id === 2 && hasResult) || (id >= 3 && hasResult && (reviewed || building));
  const isDone = (id) => (id === 1 && hasResult) || (id === 2 && reviewed) || (id === 3 && phase === "exported");
  const go = (id) => { if (canVisit(id)) { setSpace(null); setStep(id); } };
  const openDrawing = (id) => { setSpace(null); if (location.hash.slice(1) === id) { setStep(2); return; } location.hash = id; setStep(2); };
  const openProgram = (p) => { window.camStepSelect = p.part_id; openDrawing(p.result_id); setTimeout(() => { setReviewed(true); setStep(4); }, 50); };
  const newDrawing = () => { setSpace(null); setStep(1); };
  const label = (f) => f.id === 3 ? `Build in ${CADS[cad].replace("Autodesk ", "")}` : f.label;
  const pageInfo = {
    1: ["Upload a drawing", "PDF or images of one design, up to six files. The AI reads views, dimensions and the title block; you review before anything is built."],
    2: ["Review the readings", "Confirm or correct what the AI read. Confident readings are grouped; the exceptions and the AI's questions come first."],
    3: [`Build in ${CADS[cad]}`, "Every part gets a build list. You approve once; each part is built, checked against the drawing, and exported after you accept it."],
    4: ["Machining", "Fusion reads the part, the AI recommends machine, material and tools, you confirm, and the program comes back for your approval."],
  }[step];
  const activeSpace = SPACES.find((s) => s.key === space);

  return <div className="app">
    <a className="skip-link" href="#content">Skip to content</a>
    <aside className="sb" aria-label="Main navigation">
      <div className="sb-brand"><img className="sb-logo" src="/gwc-logo.svg" alt="GWC Data.Ai"/><span className="sb-name">Elvora</span></div>
      <button type="button" className="sb-new" onClick={newDrawing}><Icon name="plus"/><span>New drawing</span></button>
      <nav className="sb-nav">
        <p className="sb-group">Workflow</p>
        <ol>{FLOW.map((f) => {
          const available = canVisit(f.id), active = !space && step === f.id, done = isDone(f.id);
          return <li key={f.key}><button type="button" className={`sb-item${active ? " is-active" : ""}${done ? " is-done" : ""}`} aria-current={active ? "page" : undefined}
            aria-disabled={!available} title={label(f)} onClick={() => go(f.id)}>
            <span className="sb-step">{done ? <Icon name="check"/> : <Icon name={f.icon}/>}</span><span className="sb-label">{label(f)}</span>
            {!available && <span className="sb-lock"><Icon name="lock" label="Locked"/></span>}</button></li>;
        })}</ol>
        <p className="sb-group">Workspace</p>
        <ul>{SPACES.map((s) => <li key={s.key}><button type="button" className={`sb-item${space === s.key ? " is-active" : ""}`} aria-current={space === s.key ? "page" : undefined}
          title={s.label} onClick={() => setSpace(s.key)}><span className="sb-step"><Icon name={s.icon}/></span><span className="sb-label">{s.label}</span></button></li>)}</ul>
      </nav>
      <div className="sb-foot">
        <label className="sb-field"><span>CAD system</span><select value={cad} onChange={(e) => setCad(e.target.value)}>
          {Object.entries(CADS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label>
        <div className="sb-theme" role="group" aria-label="Theme">{THEMES.map((t) => <button key={t} type="button" aria-pressed={theme === t} onClick={() => setTheme(t)}><Icon name={t === "light" ? "sun" : "moon"}/><span className="sb-label">{t === "light" ? "Light" : "Dark"}</span></button>)}</div>
        <button type="button" className="sb-collapse" aria-expanded={!collapsed} onClick={() => setCollapsed(!collapsed)}>
          <Icon name="panel"/><span className="sb-label">{collapsed ? "Expand" : "Collapse"}</span></button>
      </div>
    </aside>

    <div className="main-col">
      <header className="tb">
        <nav className="crumbs" aria-label="Breadcrumb"><span>{activeSpace ? "Workspace" : "Workflow"}</span><span aria-hidden="true">/</span>
          <b>{activeSpace ? activeSpace.label : label(FLOW.find((f) => f.id === step))}</b></nav>
        {drawing && hasResult && <span className="tb-drawing" title="The open drawing"><span className="dot"/>Drawing <code>{drawing}</code></span>}
        <div className="tb-actions">
          {!space && step === 2 && <button type="button" className="btn-ghost tb-assist" onClick={() => document.body.classList.toggle("chat-wide")}><Icon name="spark"/> Assistant</button>}
          {phase && <span className="tb-phase">Build: <b>{phase.replaceAll("_", " ")}</b></span>}
        </div>
      </header>

      <main id="content" className="content" tabIndex="-1">
        {space === "history" && <HistoryView openDrawing={openDrawing}/>}
        {space === "programs" && <ProgramsView openProgram={openProgram}/>}
        {space === "library" && <LibraryView/>}
        {space === "system" && <SystemView/>}

        <div className="flow" hidden={Boolean(space)}>
          <div className="flow-head">
            <ol className="flow-meter" aria-label="Progress">{FLOW.map((f) => {
              const done = isDone(f.id), active = step === f.id;
              return <li key={f.key} className={`${active ? "is-active" : ""}${done ? " is-done" : ""}`} aria-current={active ? "step" : undefined}>
                <span className="fm-mark">{done ? <Icon name="check" label="done"/> : f.id}</span><span className="fm-label">{label(f)}</span></li>;
            })}</ol>
            <h1>{pageInfo[0]}</h1><p>{pageInfo[1]}</p>
          </div>

          <section className={`flow-page${step === 1 ? " is-active" : ""}`} aria-label="Upload drawing">
            <DropArt/>
            <div className="upload-grid"><div id="upload-slot" ref={upload}/><UploadAside openDrawing={openDrawing} goHistory={() => setSpace("history")}/></div>
          </section>

          <section className={`flow-page${step === 2 ? " is-active" : ""}`} aria-label="Review the readings">
            <div className="stage-grid review-stage"><div id="extract-slot" className="stage-slot" ref={extract}/><aside className="stage-slot" ref={reviewChat}/></div>
            {phaseError && step === 2 && <div className="notice notice-bad" role="alert">{phaseError}</div>}
            <div hidden ref={statistics}/>
            <div className="flow-foot"><button className="btn-ghost" type="button" onClick={() => go(1)}><Icon name="back"/> Upload</button>
              <span className="flow-note">Approve the measurements to open the build. Answering the AI's questions keeps the model true to the drawing.</span>
              {(reviewed || building) && <button className="btn-primary" type="button" onClick={() => go(3)}>Continue to build <Icon name="arrow"/></button>}</div>
          </section>

          <section className={`flow-page${step === 3 ? " is-active" : ""}`} aria-label="Build, check and export">
            {cad === "fusion" && <div className="notice" role="note">Fusion is selected: parts are still modelled in SolidWorks; machining runs in Fusion (step 4).</div>}
            <div className="workflow-slot" ref={solidworks}/>
            {phaseError && step === 3 && <div className="notice notice-bad" role="alert">{phaseError}</div>}
            <div className="flow-foot"><button className="btn-ghost" type="button" onClick={() => go(2)}><Icon name="back"/> Review</button>
              <span className="flow-note">Nothing is built until you approve. Accept a model to unlock its export.</span>
              {building && <button className="btn-primary" type="button" onClick={() => go(4)}>Continue to machining <Icon name="arrow"/></button>}</div>
          </section>

          <section className={`flow-page${step === 4 ? " is-active" : ""}`} aria-label="Machining">
            <div className="machining-slot" ref={machining}/>
            <div className="flow-foot"><button className="btn-ghost" type="button" onClick={() => go(3)}><Icon name="back"/> Build</button>
              <span className="flow-note">A program is a draft until a person approves it; prove it on the machine first (dry run, single block).</span></div>
          </section>
        </div>
      </main>
    </div>

    {busy && <div className="work-sheet" role="status" aria-live="polite"><div className={`work-card${busy.pages?.length ? " with-pages" : ""}`}>
      <div className="work-head"><div><h2>{busy.title || "Working on the drawing"}</h2><p>{busy.message || "The agents are working through this step."}</p></div></div>
      <Conveyor/>
      {busy.pages?.length > 0 && <div className="work-pages"><p>Pages read so far: inspect them now. Editing opens when the whole set is ready.</p>{busy.pages.map((page) =>
        <details key={page.no}><summary>Page {page.no} · {page.boxes.length} views · {page.read?.dims.length || 0} measurements</summary>
          <img src={`/api/page/${page.sha}`} alt={`Drawing page ${page.no}`} loading="lazy"/><p className="mono">{page.read?.dims.map((d) => `${d.id}: ${d.text}`).join(" · ")}</p></details>)}</div>}
      <small>Keep this page open while the readings finish.</small></div></div>}
  </div>;
}

createRoot(document.getElementById("studio-root")).render(<App/>);
