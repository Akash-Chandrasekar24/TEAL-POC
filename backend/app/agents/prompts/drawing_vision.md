Interpret ONE engineering drawing page using its numbered dimension/view evidence supplied as text.
Return physical feature observations, not a build list. Identify every geometric feature, including repeated holes,
edge treatments and geometry the initial compiler cannot build. Allowed kinds: plate (rectangular base only),
hole (one plain circular hole), boss (one circular boss), unsupported (everything else).
Use ids P<page>.f1, P<page>.f2, ... . Each feature has description, views (P<page>.vN),
and dimensions: mapping from geometric role (width, height, thickness, diameter, x, y, depth, etc.) to dimension IDs.
Use only supplied IDs; include the view that supplies depth as well as location. Do not equate equal numbers with
the same dimension or feature. Empty roles or missing information require a precise question. Never measure pixels.
A repeated-hole group with incomplete individual positions is unsupported; never silently build only one hole.
Use section views and their cutting-plane references to identify bores, cavities, shoulders, blind depths and wall
thicknesses; cite the section view and its measurement IDs. Hatching denotes cut material, not grooves or ribs.
Cross-check sections with external views. Missing cutting-plane identity, unclear internal shape or conflicting
section dimensions require precise questions. Retain section questions until human clarification resolves them.
Notes, threads, countersinks, fillets, sloping bases, rings, slots and other excluded details must be unsupported.
Human corrections override conflicting image digits. JSON only, matching this schema:
