"""The part's material as the drawing prints it (title block MATERIAL field, or a MATERIAL note), matched to the materials the shop
machines. Pure text matching: the read already returns the printed text; nothing is guessed when the sheet names no material."""
from __future__ import annotations

import re

# name -> patterns of how drawings print it (case-insensitive, on text with spaces/dashes/dots squeezed out)
KNOWN = {
    "Aluminium 6061": [r"6061"],
    "Aluminium 7075": [r"7075"],
    "Stainless Steel 304": [r"(ss|aisi|sus|stainless|stainlesssteel|a2)?304l?\b", r"1\.4301", r"x5crni1810"],
    "Titanium Ti-6Al-4V": [r"ti6al4v", r"ti64\b", r"(titanium)?grade5", r"tigr5"],
    "Brass": [r"brass", r"cuzn\d*", r"c360\b", r"cz12\d"],
    "Mild Steel": [r"mildsteel", r"^ms$", r"\bms\b", r"lowcarbonsteel", r"aisi10(18|20)", r"en3[ab]?\b", r"s235", r"s275", r"is2062", r"a36\b", r"ck15"],
}
_NOTE = re.compile(r"\b(material|matl|mat'?l|mat)\b\s*[:\-]?\s*(.+)", re.I)


def _squeeze(text: str) -> str:
    return re.sub(r"[\s\-_./()]+", "", text.lower())


def identify(text: str) -> str | None:
    """The known material a printed text names, or None. Aluminium is matched on the alloy number alone (6061, 7075)."""
    if not text:
        return None
    flat, spaced = _squeeze(text), text.lower().replace(".", "")          # "M.S." is MS
    for name, patterns in KNOWN.items():
        for p in patterns:
            if p.startswith("^") or r"\bms\b" == p:                                  # short codes: on the spaced text, as a whole word
                if re.search(p, spaced.strip()):
                    return name
            elif re.search(p, flat):
                return name
    return None


def drawing_material(result: dict) -> dict:
    """{"name": known name or None, "printed": the text on the sheet or "", "where": "title block" | "note" | ""}.
    The title block's MATERIAL field first, then a note that starts with MATERIAL; the first page that has one wins."""
    pages = result.get("pages") or []
    reads = [(p.get("read") or {}) for p in pages]
    for read in reads:
        printed = str((read.get("title_block") or {}).get("material") or "").strip()
        if printed and printed.lower() not in {"none", "n/a", "unknown", "-"}:
            return {"name": identify(printed), "printed": printed, "where": "title block"}
    for read in reads:
        for note in read.get("notes") or []:
            m = _NOTE.search(str(note))
            if m:
                return {"name": identify(m.group(2)), "printed": m.group(2).strip()[:120], "where": "note"}
    return {"name": None, "printed": "", "where": ""}


if __name__ == "__main__":
    for text, want in [("AL 6061-T6", "Aluminium 6061"), ("Aluminum Alloy 7075-T651", "Aluminium 7075"), ("SS304", "Stainless Steel 304"),
                       ("AISI 304L", "Stainless Steel 304"), ("Ti-6Al-4V (Grade 5)", "Titanium Ti-6Al-4V"), ("BRASS CZ121", "Brass"),
                       ("M.S.", "Mild Steel"), ("MS", "Mild Steel"), ("IS 2062 E250", "Mild Steel"), ("EN8", None), ("CAST IRON", None),
                       ("Mild Steel", "Mild Steel"), ("C360 brass", "Brass")]:
        assert identify(text) == want, (text, identify(text), want)
    r = {"pages": [{"read": {"title_block": {"material": ""}, "notes": ["MATERIAL: AL 6061-T6", "ALL DIMS IN MM"]}}]}
    assert drawing_material(r) == {"name": "Aluminium 6061", "printed": "AL 6061-T6", "where": "note"}
    print("ok")
