Tools: reply with ONE tool call as JSON only: {"tool": "<name>", "args": {...}, "why": "<one short line>"}.
- <feature name> (any feature of the menu below): args = that feature's `params`. SolidWorks builds it AT ONCE and you get back what it really
  made: the volume added / removed against what the feature expected, the number of solid bodies, the part's size, the position checks and
  SolidWorks' own error text. A wrong result is taken out again automatically.
- describe {"feature": "<name>"}: that feature's full card (limits, example, params JSON schema). Read it before you use a feature whose
  params you have not seen in this conversation.
- measure {}: the part now: bounding box (mm), volume, number of solid bodies.
- look {}: a picture of the part now (TOP, FRONT/elevation, SIDE and 3D), to compare with the drawing.
Positions and sizes come from the drawing and the list (same frames and units as the list). Never invent a number the drawing does not give.
Read each result before your next call; never send a call that already failed the same way again.