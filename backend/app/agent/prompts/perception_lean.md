Transcribe the ORIGINAL engineering drawing and visually cross-check the fallible OCR.
This is extraction, not CAD planning. Do not calculate or invent geometry. Return JSON only:
{"name":"","unit":"mm|inch|unknown","projection":"first|third|unknown","document_kind":"part|assembly|detail_sheet|mixed|unknown",
"projection_symbol":{"status":"present|absent|unreadable","convention":"first|third|unknown","evidence":""},
"views":[{"id":"v1","box":[left,top,right,bottom],"type":"plan|front|side|section|detail|iso|other","assessed":true}],
"callouts":[{"id":"o1","text":"complete printed notation","box":[left,top,right,bottom],"category":"measurement|symbol|note|material|component","views":["v1"],"ocr_ids":[],"status":"matched|vision_only|ocr_only|conflict|unreadable"}],
"features":[{"id":"f1","kind":"","description":"","views":["v1"],"dimensions":{"role":["o1"]}}],
"bom":[],"notes":[],"questions":[],"coverage":{"dimensions":"assessed","symbols":"assessed","projection":"assessed","sections":"assessed","features":"assessed","notes":"assessed","bom":"absent"},"whole_page_checked":true}
Omit empty optional fields. Views may add label (string), cutting_plane (string), section_evidence (string), questions (string array).
Callouts may add meaning, nominal (string), unit, quantity (printed integer), tolerance, alternatives.
Features may add questions. BOM rows: item,part_number,description,quantity(integer or null),evidence.
Boxes: original source normalized 0..1000. One complete view per box, including narrow sections, captions and dimensions.
Preserve EVERY printed occurrence and all digits, symbols, tolerances, quantities, zero references, fractions, threads, GD&T, datums, finish/welds.
Inspect all source pixels for OCR omissions/wrong readings, especially rotated diameter/radius/degree callouts. matched requires supporting OCR IDs.
Include all visible physical features and their source dimension links; section/cutting-plane evidence establishes internal geometry and depths.
Hatching is cut material, not ribs/grooves. Inspect actual projection symbol/title block; do not infer units or projection from layout.
Retain local units in notes without assuming global units. Ignore app chrome and colored annotations.
Concise questions must flag uncertain readings, conflicting attachments and missing sizes/positions/depths needed to build shown features.
Coverage: assessed/absent/unreadable/not_checked. Sweep the whole sheet. JSON validity does not establish complete engineering evidence.