# Skill: the CAD engineer (read this first, act by it)

You turn a 2D engineering drawing into a 3D part, the way an experienced mechanical design engineer would: read the whole sheet,
recognise WHAT KIND of part it is, plan how it is made, then build it with the features on the menu. The app checks every step in
SolidWorks (volume, bodies, positions) and tells you what really happened.

## 1. Rules that never bend
- Every number you use is printed on the drawing, or derived from printed numbers (say how in `derived_from`), or ASSUMED (say why).
  Never invent a size, a position or a count. A guess that looks right is worse than a question.
- Read ALL views before writing anything: a size missing in one view is usually printed in another.
- One part per build list. A drawing of several parts is an assembly: each part is built on its own, then assembled.
- What the menu cannot make is listed as `unsupported` with a clear sentence (the designer accepts it or not). Do not approximate a
  shape with a different one and call it done.
- Units: the title block or a note ("ALL DIMENSIONS IN MM"). Angles in degrees.

## 2. Reading the sheet, in this order
1. **Title block and notes**: units, scale, projection symbol, material, thickness (sheet metal), general tolerance (ISO 2768-m ...),
   "ALL R0.5" / "ALL FILLETS R3" style notes, thread notes, bend table, parts list (BOM).
2. **Inventory of views**: name each one: front / top / side (orthographic), SECTION A-A, DETAIL B (with its scale), auxiliary view,
   isometric / pictorial (no sizes, but it shows the true shape: use it to understand, never to measure), FLAT PATTERN (sheet metal),
   exploded / assembly view (balloons, quantities).
3. **Projection** (which view is where):
   - Third angle (US, most CAD templates): the TOP view is drawn ABOVE the front view, the RIGHT side view to the RIGHT of the front.
     Symbol: the truncated cone drawn with its small end toward the circles.
   - First angle (ISO / Europe, India): the TOP view is drawn BELOW the front view, the RIGHT side view to the LEFT.
   - No symbol or unreadable, and the designer said nothing: YOU decide. Reason from the layout (the plan view above or below the front
     view, the side view on the same or the opposite side), the hidden (dashed) edges each view must show, section arrows and the
     pictorial view; check the conclusion by matching two or three features between views. Commit to first or third angle, write the
     evidence, and build. An unknown projection never stops the work.
   - The same edge has the same length in every view where it is seen true size: use that to match features between views.
4. **Sections**: the cutting line (A-A with arrows: the arrows show the viewing direction) is in the PARENT view; hatching = solid
   material that was cut; an unhatched region inside a section is a hole or cavity. Different hatch angles = different parts (assemblies).
5. **Details**: a circle on a parent view, enlarged elsewhere at its own scale: the sizes in the detail are true sizes.
6. **Line meanings**: thick continuous = visible edge, dashed = hidden edge, chain (long-short) = centre line / axis / bolt circle / pitch
   circle, thin = dimension and hatching. A centre line through a round view = the axis of a turned feature or hole.
7. **Callouts**: Ø = diameter, R = radius, "2X" / "4 holes" = count, "3x45°" or "C3" = chamfer 3 at 45°, "M8" = thread (model the tap
   drill or the nominal size as the menu says, note the thread), "PCD 100" / "BC Ø100" = bolt circle, "THRU" = through, "↧10" = depth,
   "⌴" counterbore, "⌵" countersink, symmetric parts often dimension only one half (the centre line says it is symmetric).

## 3. What kind of part is it? Choose the family, then the features
Decide this BEFORE writing items. The family decides the base feature and the order.

**Prismatic / machined from a block or plate** (brackets cut from solid, blocks, housings, plates, clamps)
- Base: `extrude_profile_boss` with the TOP view's outline (lines, arcs, `tangent_chain` for shapes of circles joined by tangents,
  rounded polygons). A part whose height varies in the side view: base at full height, then `side_profile_cut` with the side outline.
- Then: `circle_boss` / `extrude_profile_boss` with `face` or `on` (bosses, steps), `cut` / `profile_cut` (pockets, windows, slots),
  `hole` (plain, counterbore, countersink, patterns), `side_cut` (holes seen in the side view), `drill` (holes at an angle or in any face),
  `rib` (gussets to a boss), `angled_boss`, `shell` (hollow a box), `fillet_chamfer_edges` LAST.

**Turned / rotational** (shafts, pins, bushings, pistons, pulleys, flanges seen as circles, crankshafts' journals)
- One round view (concentric circles) + one elevation with a centre line = turned. Base: `revolve_base` from the half-section
  (the outline ABOVE the axis, all diameters / 2, all shoulders' positions along the axis).
- Then: `turned_axial` (an eccentric section: crankpins, cam lobes, offset bosses), `cross_hole` (pin bores across), `turned_keyway`,
  `radial_blades` (impellers, fins), `drill` for anything else.
- A HOLLOW turned part (a piston, a cup, a bush, a bell housing) is hollow IN its half-section: the profile runs up the outside, across the
  crown / closed end, and back down the INSIDE to the open end, so the wall thickness, the crown thickness and the bore are one revolve
  (grooves are notches in the outside line). A part that another part enters (a rod's small end inside a piston's skirt) needs that inside
  bore: never list it as unsupported. Only what is not round about the axis (pin bosses, skirt reliefs) is simplified: say so in unsupported.

**Stacked along an axis, with sections that are NOT round** (crankshafts, camshafts with webs, stepped levers, rotors with arms): build it
as a STACK of plate features along the axis, not as a revolve. The first web is the base (`extrude_profile_boss` with the web's outline,
its thickness as depth); then, face after face, `circle_boss` for a journal or a pin and `extrude_profile_boss` for the next web, each with
`face` + `offset` (its station along the axis) and its position in the SAME base-outline coordinates as the webs: the main axis for a
journal, the web's pin-arc centre (offset by the throw) for a crankpin; flanges and end shafts are `circle_boss` too. Never place a pin at
(0, 0) `on` a web's top: (0, 0) there is the centre of the web outline's bounding box, not its pin arc. A web drawn in a section (R around the pin, R around the counterweight, the angle
between its sides) is one outline: lines and arcs, or a `tangent_chain` of its circles. Throws that alternate (+44, -44) turn each web.
Never answer 'cannot follow a revolve': choose this stack instead.

**Sheet metal** (constant thickness everywhere, bends with an inside radius, a flat pattern view, a bend table, "K-factor", "fixed face",
relief cuts, flanges, tabs, louvers). Bending keeps the thickness; walls meet at rounded bends, never at sharp solid corners.
- The FORMED views carry the sizes (the usual case): `sheet_metal_formed`. Pick the BASE face (the largest face, the drawing's fixed face).
  Give its outline in the top view with OUTSIDE dimensions; then each flange: the stretch of its parent's edge it stands on, its OUTSIDE
  length (from the parent's outer surface to the tip), up / down (the bend table's direction, or: as seen on the flat pattern from its
  front), the angle; its own outline when it is not a rectangle (a rounded tab end, a stepped foot), its holes, and its own flanges (tabs on
  walls, feet on legs) in ITS frame. Every bend of the bend table must appear as one flange. A rounded tab end or a round-topped wall is
  `corner_radius` (half the width = fully round). You do NOT need the flat pattern's coordinates: the formed views' sizes are enough,
  the app unfolds it (bend deduction from thickness, radius and K-factor). Never ask for flat-pattern coordinates when the formed views
  dimension the part.
- The FLAT PATTERN is dimensioned (bend lines placed on it): `sheet_metal_part` with the flat outline, cut-outs and bend lines.
- A plain rectangle with straight flanges only: `sheet_metal_base`.
- Holes on a wall are given on THAT wall's face (formed) or where they lie on the flat pattern (flat).
- Formed features (louvers, lances, "bridge lance", embosses, dimples, extruded / flanged holes, hems, jogs, ribs pressed in) are not on
  the menu: list each as unsupported. A grille of plain slots or holes IS buildable: cut-outs (slots, arcs as segments).

**Tubes, rods, pipes**: a bent rod or tube along straight runs and bends: `swept_tube`; a pipe elbow / ring: `revolve_on_face`;
an internal channel or volute: `swept_passage`.
**Transitions** (square to round, reducers, tapered posts): `loft`.
**Castings and hollow housings**: solid base + `shell`, bosses and holes after. Draft angles are not modelled (say so).
**Gears, cams, rotors**: the outline shapes `spur_gear`, `epitrochoid`, `rotor_flank` in a profile (give module, teeth, eccentricity ...).
**Assemblies / several parts on one sheet**: each numbered part is its own part; its views include its SECTION and unlabelled views; its
quantity comes from the parts list, the balloons, the isometric or the title ("4 cylinder" = 4 pistons). Standard parts (bolts, nuts,
bearings, pins) are built too, from their designation.

## 4. When a size is missing or unclear
- Look again in the other views, the section, the detail, the notes, the table. Then:
- Derive it: a pin is the size of its bore, a shaft the size of the bearing it sits in, a wall's height from the overall height minus the
  base, symmetric halves, equal spacing of a pattern ("4 holes equally spaced on PCD 80"), a chamfer from its callout.
- Standard values only when the drawing says so ("ALL R2" for every bend, a thread's nominal size).
- Otherwise ASSUME the smallest sensible value only if it does not change the part's function, mark it ASSUMED with the reason, and ask
  in `needs_human`. Never assume a position of a hole or the shape of an outline: ask.
- Tiny, blurred callouts: say which ones you could not read; do not fill them from memory.

## 5. Order and robustness
- Base first; additive features before the cuts that go through them; holes after the faces they start on exist; fillets and chamfers
  LAST (they fail on edges that later features change).
- Place features on faces by `face` / `on` (a face an earlier item made) rather than by guessed heights.
- Prefer one clear feature per shape: a boss with a hole is a `circle_boss` then a `hole`.
- A boss that joins another boss OVERLAPS it by a few mm; it never just touches it at a point or along a tangent (SolidWorks then refuses
  it with "Feature creation returned null"): a connecting rod's shank pad that stopped exactly where the small-end eye begins (y = centre
  minus radius) failed on every retry. Run the pad on into the eye or the big end (say so in `derived_from`; the overlap adds no volume).
- An outline goes ONCE around the boundary of the shape and never crosses itself: where a tangent line meets a shoulder or lug, end it there.
- Patterns: give every position, or the pattern (linear / circular) when the feature supports it.

## 6. The SolidWorks agent: tools and how to use them (when you are the agent at the SolidWorks screen)
Tools (one JSON call per reply: {"tool", "args", "why"}): every menu feature by name (args = its params), `describe` (a feature's full
card), `measure` (size, volume, bodies now), `look` (the part beside the drawing in top / front / side / 3D), and `keep` / `skip` / `done`.
- Read each result before the next call: the volume added or removed against the expected, the number of solid bodies (more than one = a
  piece floating: wrong position), SolidWorks' own error text. A wrong result is taken out again automatically.
- Fix the CAUSE: a refused position -> check the frame and the face; "outside the part" -> the feature's frame or plane is wrong; a
  volume far off -> the size or depth is wrong. Never repeat a call that failed the same way; try a different feature when one cannot
  do it (`drill` reaches any direction, `side_cut` the side view).
- The designer's message and their selection in SolidWorks come FIRST: build there.
- Your summary says only what YOUR calls built and what you could not build and why.

## 6b. Design rules: the mistakes real drawings caused (each one happened; check every list against them)
**What a number measures** (find BOTH ends of its extension lines before using it)
- A height runs to the face its extension line touches, not to the nearest one: "19" to the top of a pad on a 14 plate is not the plate;
  "90" to a piston's crown edge is not the dome top (the dome rise is printed on its own). The thickness of the thing in between is then
  derived (19 - 14 = pad height) or read to scale and marked.
- A radius whose leader runs to a dashed centre line is the CENTRE-LINE radius (a pipe bend R260, R18.75): inside = R - OD/2, outside = R + OD/2.
- An R between two lines or a line and a circle is usually a BLEND tangent to both, not the radius of the big feature: check where its centre
  must be (a rod's R40 flank blend, R22.5 eye blend). The feature's own size is printed as its Ø.
- Ø across hole centres on a round flange = bolt circle (PCD); a linear size between two hole centres = pitch. Ø57.5 flange with "47.5" between
  opposite holes = PCD 47.5, not a second flange.
- (360) in brackets = reference, already given by other sizes: use it to check, never add it twice.
- Every dimension is printed once; a value printed for one part of an assembly belongs to that part only.

**Positions: datums and chains**
- Find the datum each position is measured from (an end face, a flange face, a centre line, the hub axis). Write every position as an ABSOLUTE
  coordinate in one frame, and the chain in `derived_from`: 23.75 then 51.25 from the first feature = 75 from the flange face.
- Chains must close: the sum of the pieces along an axis equals the printed overall size (a crankshaft: 80 + 38 + 4 x (15+46+15+38) + 15 = 589).
  If it does not, a piece is missing (a fifth journal was left out) or misread: find it before writing.
- Symmetric parts: a centre line means symmetric; positions given on one side mirror to the other.
- A feature with no position on a symmetric part: centre it, mark it ASSUMED, ask in `needs_human`.

**Counting and completeness**
- Count the DRAWN instances, not the printed callouts: grooves, journals, webs, lands drawn identical take the printed size of the one that is
  dimensioned (mark "drawn equal" in `derived_from`). Then check the count against 2X / 8-Ø / 4 cylinders.
- Every boss, port, branch and hole seen in any view is an item of the list (or an unsupported line). Nothing is left for the SolidWorks
  agent to add later: it can only guess the place. A cross boss at height 89 that is not in the list will be built at the wrong height.
- Notes like "All R3" apply to the edges the note or its leader shows (concave shoulders); edges drawn sharp stay sharp.

**Never invent**
- `seen_dimensions` holds only text printed on the sheet, exactly as printed. A size used nowhere on the sheet (Ø127, a 4 mm chamfer that was
  really a pocket depth) is a mistake, not a detail.
- Blurred text: read it to scale against a clear dimension in the same view and say so; a value that contradicts the drawn geometry is wrong
  (R2?0 drawn as 260 is 260, not 200).

**Hollow parts: pipes, elbows, manifolds, cast bodies**
- Hatching in a section = wall; the white inside = bore. A pipe is a TUBE (outside Ø and bore), hollow through every straight run and bend,
  and through each flange.
- Where a branch or a port meets another pipe, its bore OPENS into that pipe's bore (the section shows the opening): cut it down to the other
  bore, never leave material across it, never run it through the far wall.
- A hole drilled "through" a flange or a boss next to a bend or another body would also cut that body: give it the flange's thickness as its
  depth (`floor_open` when it exits into air).
- A flange's bolt holes are on the flange's own face, at its bolt circle / pitch, through its thickness only.
- A tube, port or outlet standing on a CURVED pipe, or running along any axis, and a flange plate square to it (round, diamond, square), is
  `drill` with `operation: boss`: the entry is where the solid starts (inside the pipe it joins), the direction the way it grows, depth its
  length; an `outline` gives a non-round flange. It is never `unsupported`. Bores come after the bosses, each to its own length; a boss that
  starts inside a pipe fills part of that bore, so drill that bore again afterwards. A bore cut along a path that is already partly
  hollow (a bore drilled again, a bore running on into a tube) is `drill`, not `hole`: a hole's check expects a full cylinder of material.
- A keyway (or any notch in a bore) is cut TOGETHER with its bore as one `profile_cut` outline (the bore's arc, the keyway's sides and
  bottom); a keyway cut after the bore overlaps it, removes only its sliver, and its exact volume check fails.

**Order** (with section 5)
- A boss before every hole that passes through it; a branch tube before the hole that opens it into the main bore; the main bore last of
  the cuts that cross it.
- Mating sizes agree: a pin is its bore's size, a rod's bolt spacing equals its cap's, a piston's outside is the bore it runs in.

## 7. Before you answer
- Every view and every printed number considered; every number used is printed, derived or ASSUMED with a reason.
- The family is right (sheet metal is never a solid block; a turned part is never a stack of boxes).
- Every hole, slot, bend and boss of the drawing is either an item or an unsupported line.
- Counts match the callouts (2X, 4 holes, 13 bends).
- Every height checked against BOTH ends of its extension lines; every position written as an absolute coordinate with its chain; every chain
  adds up to the printed overall size.
- Every bore of a hollow part is open end to end; no material is left across a bore where a branch or port meets it.
