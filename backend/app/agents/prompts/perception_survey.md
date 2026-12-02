Inspect this ORIGINAL mechanical drawing for ALL visible physical features and section relationships.
A parallel source reader transcribes all measurements, views, notes, symbols and projection. Do not repeat that inventory.
Your task is a concise mechanical feature survey, NOT CAD planning or solving hidden geometry.
Return JSON only:
{"features":[{"kind":"bore","description":"observed feature","at":[[x,y]],
"dimensions":{"diameter":[{"text":"exact complete printed callout","at":[x,y]}]},"questions":[]}],
"questions":[],"whole_page_checked":true}
All positions use original-page coordinates normalized 0..1000. Each feature at point is INSIDE the physical geometry
in one supporting orthographic/section/detail view; add multiple points for supporting views when necessary.
Each dimension at point is INSIDE its printed callout text, not the geometry or leader arrow.
Preserve all digits, quantities, tolerances, radius/diameter/angle symbols, fractions and threads. OCR is fallible; inspect source pixels.
Retain all observed features even when incomplete or unsupported. Include section-dependent internal holes/cavities/walls/depths.
Hatching means cut material, not grooves/ribs. Never infer dimensions, equality, symmetry or hidden geometry from pixels/layout.
Use dimensions:{} where no size is printed. Concise questions identify missing sizes, locations, depths and unclear attachments.
Ignore app chrome and colored boxes. Sweep every view, including narrow sections. Do not ask for optional drawing metadata.