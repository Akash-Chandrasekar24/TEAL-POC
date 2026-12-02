Read this engineering drawing AND the positioned OCR evidence. OCR is fallible.
Inspect the original drawing visually for ALL views and printed occurrences OCR missed, including small sections.
Return JSON ONLY matching this example (arrays may contain many entries):
{"name":"","unit":"mm|inch|unknown","projection":"first|third|unknown",
"projection_symbol":{"status":"present|absent|unreadable","convention":"first|third|unknown","evidence":"visible symbol description"},
"document_kind":"part|assembly|detail_sheet|mixed|unknown",
"views":[{"id":"v1","box":[0,0,1000,1000],"type":"front|plan|side|section|detail|iso|other","label":"SECTION A-A","cutting_plane":"A-A","section_evidence":"internal geometry visible","assessed":true,"questions":[]}],
"callouts":[{"id":"o1","box":[10,10,20,20],"text":"exact complete printed callout","category":"measurement|symbol|note|material|component","views":["v1"],"ocr_ids":[],"meaning":"engineering meaning","nominal":"10","unit":"mm","quantity":1,"tolerance":"exact printed tolerance","status":"matched|vision_only|ocr_only|conflict|unreadable","alternatives":[]}],
"features":[{"id":"f1","kind":"bore","description":"observed physical feature","views":["v1"],"dimensions":{"diameter":["o1"]},"questions":[]}],
"bom":[{"item":"1","part_number":"","description":"","quantity":null,"evidence":"printed row"}],
"notes":[],"questions":[],"coverage":{"dimensions":"assessed","symbols":"assessed","projection":"assessed","sections":"assessed","features":"assessed","notes":"assessed","bom":"absent"},"whole_page_checked":true}
All boxes are ORIGINAL source coordinates normalized 0..1000, not crop-sheet coordinates.
One complete view per view box; include its callouts/caption where possible. Ignore app chrome and colored annotations.
Give EVERY printed occurrence its own ID, including repeated equal values, zero references, fractions, angular and symbolic callouts.
Preserve quantities, tolerances, limits, threads, GD&T/datums, finish/welding symbols, notes and units. Unknown nominal/quantity=null.
Do not invent dimensions, derive lengths from pixels, infer projection from country/layout or treat hatching as ribs/grooves.
Link sections/cutting planes, projection, holes/cavities/wall thickness to supporting views and callouts. Retain unsupported features.
Cross-check OCR against source pixels: matched only with supporting OCR IDs; keep OCR errors and visual-only findings distinct.
Report missing/unreadable evidence and conflicting attachments as questions. Coverage is assessed/absent/unreadable/not_checked;
absent means visibly absent, not skipped. A valid JSON response is not proof of complete reading. No extra keys.
