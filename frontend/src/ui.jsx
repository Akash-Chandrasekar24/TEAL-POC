import React, { useLayoutEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import "./studio.css";

// Three pages: Upload -> Review (AI reading, questions, your answers) -> SolidWorks (parts, build lists, one approval, build, check, export).
// SolidWorks opens once the review is complete (or a build already exists). The four human pauses are unchanged.
const FLOW = ["Upload", "Review", "SolidWorks", "Machining"];
const CADS = { solidworks: "SolidWorks", fusion: "Autodesk Fusion" };
const savedCad = () => { try { const v = localStorage.getItem("elvora.cad"); return CADS[v] ? v : "solidworks"; } catch (e) { return "solidworks"; } };

function App() {
  const [step, setStep] = useState(location.hash ? 2 : 1);
  const [cad, setCad] = useState(savedCad);
  const [hasResult, setHasResult] = useState(false);
  const [phase, setPhase] = useState("");
  const [busy, setBusy] = useState(null);
  const [phaseError, setPhaseError] = useState("");
  const [reviewed, setReviewed] = useState(false);
  const [, refreshLayout] = useState(0);
  const statistics = useRef(null);
  const upload = useRef(null), extract = useRef(null), reviewChat = useRef(null), solidworks = useRef(null), machining = useRef(null);

  const building = Boolean(phase);                                   // a SolidWorks job exists (building, paused, preview, accepted ...)

  function placeLegacyNodes() {
    const move = (node, host) => { if (node && host && node.parentNode !== host) host.appendChild(node); };
    document.body.dataset.step = String(step);
    move(document.querySelector("#upload-panel"), upload.current);
    move(document.querySelector("#main"), extract.current);
    move(document.querySelector("#summary"), statistics.current);
    move(document.querySelector("#agent-chat"), document.querySelector("#review-conversation-slot") || reviewChat.current);
    move(document.querySelector("#solidworks-page"), solidworks.current);
  }

  useLayoutEffect(() => { placeLegacyNodes(); });
  useLayoutEffect(() => {                                            // the chosen CAD system, readable by the other scripts
    window.cadSystem = () => cad; document.body.dataset.cad = cad;
    try { localStorage.setItem("elvora.cad", cad); } catch (e) { /* private window: the choice lasts for this visit */ }
    window.dispatchEvent(new CustomEvent("cadchange", { detail: cad }));
  }, [cad]);
  useLayoutEffect(() => { if (step === 4) window.camStepOpen?.(machining.current); }, [step]);

  useLayoutEffect(() => {
    const onResult = (event) => {
      setHasResult(true);
      const job = event.detail?.job;
      setPhase(job?.phase || event.detail?.phase || "");             // a newly opened drawing must not inherit another one's build state
      setPhaseError("");
      setStep((current) => current === 1 ? 2 : current);
      refreshLayout((value) => value + 1);
    };
    const onJob = (event) => {
      const job = event.detail?.job || event.detail || {};
      if (job.phase) {
        setPhase(job.phase);
        setPhaseError("");
        if (job.phase === "awaiting_review") setStep(3);
      }
    };
    const onProcessing = (event) => setBusy(event.detail?.busy ? event.detail : null);
    const onError = (event) => setPhaseError(event.detail?.message || "The operation could not be completed.");
    const onReviewed = (event) => setReviewed(Boolean(event.detail?.done));
    window.addEventListener("studio:result", onResult);
    window.addEventListener("studio:job", onJob);
    window.addEventListener("studio:processing", onProcessing);
    window.addEventListener("studio:error", onError);
    window.addEventListener("studio:reviewed", onReviewed);
    const hasExisting = Boolean(document.querySelector("#main")?.dataset.resultId);
    if (hasExisting) {
      setHasResult(true);
      setStep(2);
      placeLegacyNodes();
    }
    window.studioNavigate = (page) => setStep(page);
    window.addEventListener("hashchange", () => { if (location.hash) setStep((current) => current === 1 ? 2 : current); });
    return () => {
      window.removeEventListener("studio:result", onResult);
      window.removeEventListener("studio:job", onJob);
      window.removeEventListener("studio:processing", onProcessing);
      window.removeEventListener("studio:error", onError);
      window.removeEventListener("studio:reviewed", onReviewed);
      delete window.studioNavigate;
    };
  }, []);

  const canVisit = (index) => index === 1 || (index === 2 && hasResult) || (index >= 3 && hasResult && (reviewed || building));
  const titles = {
    1: ["From drawing to dimension.", "Start with your drawing. Shape what comes next."],
    2: ["Your drawing. Understood.", "Confident readings move forward. Review the exceptions and talk through the details with your agent."],
    3: ["SolidWorks. Build it, check it, export it.", "Every part gets a build list, you approve once, SolidWorks builds each part in 3D. Compare each model with your drawing, then export."],
    4: ["Machining. Tools and G-code.", "Every machine tool with its speed, feed and the operations it does; open a tool's code to see exactly the lines it runs. Edit the program and approve it for the machine."]
  };
  const move = (value) => setStep(value);

  return <>
    <header className="studio-header">
      <div className="brand-lockup"><img className="brand-logo" src="/gwc-logo.svg" alt="GWC Data.Ai"/><h1>Elvora</h1></div>
      <div className="header-actions"><button type="button" className="history-btn">Recent drawings</button><label className="cad-pick"><span>CAD</span><select value={cad} aria-label="CAD system" onChange={(e) => setCad(e.target.value)}>{Object.entries(CADS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label></div>
    </header>
    <div className="studio-frame">
      <nav aria-label="Drawing workflow"><ol className="stepper">{FLOW.map((flowLabel, i) => {
        const label = i === 2 ? CADS[cad] : flowLabel;
        const page = i + 1, available = canVisit(page), active = page === step, done = (page === 1 && hasResult) || (page === 2 && reviewed) || (page === 3 && phase === "exported");
        return <li key={label}><button type="button" className={`stepper-item${active ? " active" : ""}${done ? " done" : ""}${available ? " available" : ""}`} aria-current={active ? "step" : undefined} aria-disabled={!available} onClick={() => available && move(page)}><span className="step-dot">{done ? "✓" : page}</span><span>{label}</span></button></li>;
      })}</ol></nav>
      <div className={`studio-intro${step === 1 ? " welcome" : ""}`}><span className="eyebrow">{step === 1 ? "YOUR NEXT CREATION" : `STEP ${step} OF ${FLOW.length} · ${FLOW[step-1]}`}</span><h2>{titles[step][0]}</h2><p>{titles[step][1]}</p></div>

      <section className={`studio-page${step === 1 ? " active" : ""}`} aria-label="Upload drawing">
        <div className="upload-layout"><div id="upload-slot" ref={upload}/><p className="upload-assurance">Review the measurements. Approve the build. Confirm before export.</p></div>
      </section>

      <section className={`studio-page${step === 2 ? " active" : ""}`} aria-label="Extraction and measurement review">
        <div className="stage-grid review-stage"><div id="extract-slot" className="stage-slot" ref={extract}/><aside className="stage-slot" ref={reviewChat}/></div>
        {phaseError && step === 2 && <div className="msg err" role="alert">{phaseError}</div>}
        <div hidden ref={statistics}/>
        <div className="step-footer"><span className="step-footnote">Approve the measurements to open SolidWorks. Answering the AI's questions is optional but keeps the model true to the drawing.</span><div className="actions"><button className="btn secondary" type="button" onClick={() => move(1)}>Back</button>{(reviewed || building) && <button className="btn" type="button" onClick={() => move(3)}>Go to SolidWorks <span aria-hidden="true">→</span></button>}</div></div>
      </section>

      <section className={`studio-page${step === 3 ? " active" : ""}`} aria-label="SolidWorks: build, check and export">
        {cad === "fusion" && <div className="msg cad-note" role="note">Autodesk Fusion is selected. Building the 3D model in Fusion is not connected yet, so the model is still built in SolidWorks. Machining uses Fusion CAM: open step 4 and download the Fusion job.</div>}
        <div className="workflow-slot" ref={solidworks}/>
        {phaseError && step === 3 && <div className="msg err" role="alert">{phaseError}</div>}
        <div className="step-footer"><button className="btn secondary" type="button" onClick={() => move(2)}>Back to review</button><span className="step-footnote">Nothing is built until you approve. Accept a model to unlock its export.</span>{building && <button className="btn" type="button" onClick={() => move(4)}>Go to machining <span aria-hidden="true">→</span></button>}</div>
      </section>

      <section className={`studio-page${step === 4 ? " active" : ""}`} aria-label="Machining: tools and G-code">
        <div className="machining-slot" ref={machining}/>
        <div className="step-footer"><button className="btn secondary" type="button" onClick={() => move(3)}>Back to SolidWorks</button><span className="step-footnote">A program is a draft until a person approves it; prove it on the machine first (dry run, single block).</span></div>
      </section>
    </div>
    {busy && <div className="processing-overlay" role="status" aria-live="polite"><div className={`processing-card${busy.pages?.length ? " with-pages" : ""}`}><div className="processing-spinner" aria-hidden="true"/><h2>{busy.title || "Processing drawing"}</h2><p>{busy.message || "The agents are working through this step."}</p>
      {busy.pages?.length > 0 && <div className="processing-pages"><p>Inspect completed pages now. Measurement editing opens when the full set is ready.</p>{busy.pages.map(page => <details key={page.no}><summary>Page {page.no} · {page.boxes.length} views · {page.read?.dims.length || 0} measurements</summary><img src={`/api/page/${page.sha}`} alt={`Completed drawing page ${page.no}`} loading="lazy"/><p>{page.read?.dims.map(d => `${d.id}: ${d.text}`).join(" · ")}</p></details>)}</div>}
      <small>Keep this page open while the remaining readings finish.</small><div className="processing-track"/></div></div>}
  </>;
}

createRoot(document.getElementById("studio-root")).render(<App/>);
