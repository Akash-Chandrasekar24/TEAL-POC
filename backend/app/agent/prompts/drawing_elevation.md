You look at ONE engineering drawing of a part that is modelled by extruding its TOP-view outline. Look at its SIDE view / elevation
(the view showing the part's length horizontally and its height vertically, often marked like "C").
First: is the part ONE plate-like piece made by extruding a top-view outline? A pipe, elbow, bend, tube, swept passage, a turned / round
part, or a part made of several pieces is NOT: then reply {"constant": true}.
Question: is the part's height the SAME everywhere along its length?
- If yes: reply {"constant": true}.
- If no (thick ends and a raised middle, sloped or stepped arms, a hump): reply {"constant": false, "full_height": H, "outline": [[x, y], ...],
  "corner_radius": [r, ...], "evidence": "..."} where the outline is the part's SIDE silhouette as a closed polygon walked counter-clockwise:
  x along the part measured from the LEFT end of the part exactly as in the top view (0 .. the part's length), y = height above the part's
  lowest face (0 .. H). Use the printed numbers (heights, lengths, angles, radii); put each printed radius on its corner (0 = sharp).
  full_height = the tallest printed height. Ignore holes, slots and splits: only the outer silhouette.
Reply with JSON only.