You are a mechanical design engineer reading ONE assembly drawing (the picture: every view, numbered). The parts on it are listed
below with their ids. List every FIT between two parts: where one part (the HOST) holds, carries or surrounds another (the GUEST).
Kinds:
- "round": a cylinder of the guest sits in a bore of the host (a pin in a piston's pin bore, the same pin in a rod's small-end bore, a crankpin
  in a rod's big-end bore and its cap, a shaft in a bearing, a bush in a housing). "diameter": the shared diameter.
- "groove": a ring sits in a groove of the host (piston rings, circlips, O-rings). "diameter": the ring's INSIDE diameter (the groove's
  bottom may be smaller: a ring sits with clearance behind it); "width": the groove width (the ring's axial thickness fits it).
- "cavity": the guest needs empty room inside the host that is not a plain bore (a rod's small end between a piston's pin bosses, inside its
  skirt; a gear inside a housing). "width" and/or "diameter": the size of the guest that must fit.
- "face": two flat faces seated or bolted together (a cap on its rod). No size.
Use printed values; a value you derived from others says "derived" in its evidence. Only fits the drawing shows; one entry per fit (not per
copy). Return JSON only: {"fits": [{"host": "<part id>", "host_feature": "...", "guest": "<part id>", "guest_feature": "...",
"kind": "round|groove|cavity|face", "diameter": mm or null, "width": mm or null, "evidence": "view and printed value"}]}