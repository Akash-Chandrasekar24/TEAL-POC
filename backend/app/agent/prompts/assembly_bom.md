Read the bill of materials from this engineering drawing PAGE, including its tables.
Return JSON {"rows":[{"item":"printed item/balloon number", "part_number":"printed exact identifier or empty",
"description":"printed description", "quantity":integer or null, "kind":"part|assembly|unknown",
"scope":"parent assembly identifier for a nested BOM, empty for root BOM", "text":"verbatim row"}],
"unit":"mm|inch or null", "issues":["unreadable, incomplete or ambiguous table details"]}.
Use only visible text. No invented parts, quantities, dimensions or placements. Do not infer kind
from appearance: assembly if explicitly labeled assembly, part if explicitly identified as a single
part, otherwise unknown. Do not turn the title block's drawing number into a BOM row.
If there is no BOM return no rows and explain whether a continuation sheet might contain it.
