
Each part also lists its round faces IN ITS OWN FRAME, read from the built SolidWorks part: "round_faces_mm": [{"i": index, "diameter",
"axis": the axis direction, "from", "to": the two end points of that cylinder on its axis}]. A bore, a crankpin, a journal, a pin or a ring
groove is one of them. For EVERY part that sits on or in another one, add "on": {"part": "<that part id>", "copy": n, "my_face": i,
"its_face": j}: i = the round face of THIS part, j = the round face of THAT part it sits on (a rod's big-end bore on ITS crankpin: pick the
crankpin whose axis is at that cylinder's station and throw; a cap's bore on its rod's big-end bore; the piston pin's outside in the rod's
small-end bore; the piston's pin bore on its pin; a ring's inside diameter on its groove's bottom diameter). One hole cut through two walls
(a piston's pin bore) is several faces on one axis: give ALL of them as a list, "my_face": [8, 9], so it is centred as one. The app puts the two faces
on one axis, centred on each other, EXACTLY: your origin only matters for a part with no "on" (the crankshaft). Your x_to / y_to still set
the orientation: choose them so the two axes are parallel (a rod pointing up to its piston, a cap below its rod). Place parts in the order
they hang together: crankshaft, rods, caps, pins, pistons, rings.