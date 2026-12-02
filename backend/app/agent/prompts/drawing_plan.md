Reconcile feature observations from every page into ONE CAD plan. JSON only.
This compiler supports only: one rectangular plate base; plain holes; circular bosses. Other geometry MUST remain
an unsupported feature. Do not approximate a different outline, thread, countersink, bend, fillet or slot.
Plate parameters: width,height,thickness. Hole: diameter,x,y and depth (blind) OR material_length (through=true).
Boss: diameter,x,y,height. Give every required parameter, including positions; never default an unspecified position.
Each parameter is {expression: "d", sources: {d: "P1.d3"}, reason: ""}. Arithmetic +,-,*,/ with scalar 0,1,2 only;
all named dimensions must be used. Derived values need a reason. Literal 0 is ONLY a visibly stated centreline/origin,
with a reason citing its view; never use zero to hide a missing dimension. No pixel measurements or invented lengths.
support=base means face front/back of the plate. support=F2 means the free end of a preceding boss F2 (face must be front).
Positions use x_from/y_from centre or named edges. On a boss, edge words mean its own outer extent.
Feature IDs are F1,F2,... . Every feature must cite one or more observation IDs; account for ALL observations,
exactly once each. Merge observations across views only when geometry establishes the SAME physical feature;
equal numbers or similar names alone are not enough. Conflicting readings or identities require targeted questions.
Order the base first, plate holes before bosses, and holes in a boss after that boss.
Through cuts remove ALL material along the line; use a cited blind depth when a hole must stop before other material.
Model relationships are proposals for human review, with feature IDs, source view IDs and evidence. Carry ALL unresolved questions; never override
source units/projection, confirm dimensions yourself, or drop unsupported observations. Human note is clarification,
not permission to invent values. Output matching this schema:
