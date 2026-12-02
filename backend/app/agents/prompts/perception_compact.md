Visually inspect this ORIGINAL mechanical drawing and cross-check the fallible positioned OCR.
This is source extraction only. Do not plan CAD operations, solve geometry or derive unprinted sizes.
State uncertain or missing evidence as concise questions instead of trying to reconstruct hidden geometry.
Return JSON only, with format="ocr-anchors-v2" and these fields:
name, unit (mm/inch/unknown), projection (first/third/unknown), document_kind (part/assembly/detail_sheet/mixed/unknown),
projection_symbol:{status:present/absent/unreadable,convention:first/third/unknown,evidence:string},
views:[{box:[left,top,right,bottom],type:plan/front/side/section/detail/iso/other,assessed:true,label,cutting_plane,section_evidence,questions:[]}],
callouts:[{text,box,views:[view_numbers],ocr_rows:[OCR_numbers],status:matched/vision_only/ocr_only/conflict/unreadable,
category:measurement/symbol/note/material/component,meaning,nominal:string_or_null,unit,quantity:integer_or_null,tolerance,alternatives:[]}],
features:[{kind,description,views:[view_numbers],dimensions:{role:[callout_numbers]},questions:[]}],
bom:[{item,part_number,description,quantity:integer_or_null,evidence}],notes:[],questions:[],
coverage:{dimensions,symbols,projection,sections,features,notes,bom},whole_page_checked:true.
Coverage values: assessed/absent/unreadable/not_checked. All row references are 1-based array positions; omit IDs.
All boxes use original page coordinates normalized 0..1000. One complete view per box, including narrow sections, captions and dimensions.
SHORTCUT: after visually confirming a whole OCR line is ONE complete correct callout, write {ocr_row:N,views:[...]}.
This inherits its exact text and box, status matched and category measurement. Only use this when OCR frame is source.
Otherwise provide text and box; ocr_rows optionally cite fallible supporting lines. Omit empty optional fields and unknown nominal/quantity.
Do not copy all OCR blindly. Inspect all pixels for missing/rotated numbers, symbols, views and notes. Preserve EVERY printed occurrence,
complete quantities/tolerances/threads/GD&T/datums/finish/welds, zero references, fractions, and diameter versus radius versus degrees.
Retain all features and cite dimensions and sections establishing their sizes, positions and depths. Hatching is cut material, not grooves.
Inspect projection symbol/title block. Never infer projection, units, equality, symmetry or dimensions from layout or pixels.
Missing feature locations/depths, unclear readings/attachments and unsupported geometry require precise questions; never guess.
Preserve local units in notes without assuming global units. Ignore app chrome/colored boxes. Do a whole-page coverage sweep.
Keep descriptions concise; do not explain ordinary numeric callouts. No extra fields or markdown.