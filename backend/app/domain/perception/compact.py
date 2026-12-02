"""OCR-anchored transport expanded into the unchanged strict evidence contract."""
import json
from app.agents.prompts import load as load_prompt

VERSION = "ocr-anchors-v2"
PROMPT = load_prompt("perception_compact")


def context(ocr):
    width,height=ocr["width"],ocr["height"]
    lines=[[line["text"],[round(v*1000/(width if i%2==0 else height)) for i,v in enumerate(line["box"])]]
           for line in ocr["lines"]]
    return json.dumps({"ocr_frame":ocr.get("coordinate_frame"),"ocr_angle":ocr.get("angle"),
                       "ocr_rows_1_based":lines},ensure_ascii=False,separators=(",",":"))


def _quantity(value):
    # Normalize an integer serialized as text, never infer a missing quantity.
    if isinstance(value,str) and value.isascii() and value.isdecimal():
        return int(value)
    return value


def expand(data, ocr):
    anchored=is_anchored(data)
    if isinstance(data,dict) and "format" not in data and not anchored:
        return data  # Verbose replies still pass through strict schema validation.
    if not isinstance(data,dict) or data.get("format",VERSION)!=VERSION:
        raise ValueError("Unknown extraction transport")
    result={k:v for k,v in data.items() if k!="format"}
    for name in ("views","callouts","features"):
        if not isinstance(result.get(name),list) or any(not isinstance(row,dict) for row in result[name]):
            raise ValueError("Evidence collections must contain objects")
    def refs(values,kind):
        if not isinstance(values,list): raise ValueError("Source references must be arrays")
        count={"v":len(result["views"]),"o":len(result["callouts"]),"ocr":len(ocr["lines"])}[kind]
        if any(type(n) is not int or not 1<=n<=count for n in values):
            raise ValueError("Unknown source reference")
        return [ocr["lines"][n-1]["id"] if kind=="ocr" else f"{kind}{n}" for n in values]
    if any("id" in row for row in result["views"]): raise ValueError("Use transport row references")
    result["views"]=[{**row,"id":f"v{i}"} for i,row in enumerate(result["views"],1)]
    callouts=[]
    for i,row in enumerate(result["callouts"],1):
        row=dict(row)
        if "id" in row or "ocr_ids" in row: raise ValueError("Use transport row references")
        if "ocr_row" in row:
            index=row.pop("ocr_row")
            ids=refs([index],"ocr")
            if ocr.get("coordinate_frame")!="source":
                raise ValueError("Rotated OCR boxes cannot anchor source observations")
            if {"text","box","ocr_rows","status"} & row.keys():
                raise ValueError("OCR anchors cannot override inherited source fields")
            source=ocr["lines"][index-1]
            row.update(text=source["text"],box=[round(v*1000/(ocr["width"] if j%2==0 else ocr["height"]))
                                               for j,v in enumerate(source["box"])],ocr_ids=ids,status="matched")
        else:
            row["ocr_ids"]=refs(row.pop("ocr_rows",[]),"ocr")
        row.update(id=f"o{i}",views=refs(row.get("views",[]),"v"))
        if "confidence_support_views" in row:
            row["confidence_support_views"]=refs(row["confidence_support_views"],"v")
        row.setdefault("category","measurement")
        if "quantity" in row: row["quantity"]=_quantity(row["quantity"])
        callouts.append(row)
    result["callouts"]=callouts
    features=[]
    for i,row in enumerate(result["features"],1):
        if "id" in row: raise ValueError("Use transport row references")
        dimensions=row.get("dimensions",{})
        if not isinstance(dimensions,dict): raise ValueError("Feature dimensions must be an object")
        features.append({**row,"id":f"f{i}","views":refs(row.get("views",[]),"v"),
                         "dimensions":{role:refs(indices,"o") for role,indices in dimensions.items()}})
    result["features"]=features
    if "bom" in result:
        if not isinstance(result["bom"],list) or any(not isinstance(row,dict) for row in result["bom"]):
            raise ValueError("BOM rows must be objects")
        result["bom"]=[{**row,"quantity":_quantity(row.get("quantity"))} for row in result["bom"]]
    return result


def is_anchored(data):
    if not isinstance(data,dict): return False
    if data.get("format")==VERSION: return True
    # Some providers omit the format marker. Recognize the explicit transport
    # fields, never infer a measurement, coordinate or source reference.
    rows=data.get("callouts",[])
    return (isinstance(rows,list) and any(isinstance(row,dict) and ("ocr_row" in row or "ocr_rows" in row)
                                        for row in rows)) or (
        isinstance(data.get("views"),list) and bool(data["views"]) and
        all(isinstance(row,dict) and "box" in row and "id" not in row for row in data["views"]))
