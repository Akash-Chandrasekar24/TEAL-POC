{{> perception_page}}
Also identify every distinct drawing view on the ORIGINAL page. Add a top-level
"regions" array with one {"box": [left, top, right, bottom]} per view.
Coordinates are normalized to 0..1000 relative to the entire supplied image.
Find complete orthographic, section, detail and isometric views, including narrow
side sections. One complete view gets ONE box, never separate boxes for its holes,
edges, hatching or dimension clusters. Include its dimension callouts when space
permits. Keep adjacent views separate. Avoid overlaps and duplicate/contained
boxes for the same view. A caption such as A-A belongs to its associated view.
Ignore existing colored rectangle annotations, app chrome, tables and title blocks.
Do not enclose several unrelated views in a single box. Report uncertainty in issues.
Return an empty regions array only if no drawing views are present.
