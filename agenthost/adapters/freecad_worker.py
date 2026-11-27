# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Runs inside FreeCAD's headless interpreter (freecadcmd). The FreeCAD adapter (adapters/freecad.py) starts it for one
operation: the request is a JSON file named by SOR_CAD_REQUEST, the answer goes to SOR_CAD_RESPONSE.

Models follow one convention, so an agent can edit them without arbitrary code:
- a spreadsheet "Params" whose aliased cells are the model's named parameters (lengths in mm, density in kg/m3);
- a spreadsheet "PLM" with the attributes a PLM maps (part_number, name, material);
- the solid is the object named "Body"; an assembly has an App::Part "Assembly" of App::Link components.

Operations: build_demo, summary, set_parameters, export_step, tessellate, components.
"""
import json
import os
import traceback

import FreeCAD as App
import Part

PARAMS, PLM = "Params", "PLM"
# No .FCBak files beside managed models: the system of record keeps every version.
App.ParamGet("User parameter:BaseApp/Preferences/Document").SetBool("CreateBackupFiles", False)


def _text(sh, cell):
    return (sh.getContents(cell) or "").lstrip("'")


# ---------------------------------------------------------------------------------------------- models
def _sheet(doc, name, rows, alias=True):
    sh = doc.addObject("Spreadsheet::Sheet", name)
    for i, (key, value) in enumerate(rows, start=1):
        sh.set(f"A{i}", key)
        sh.set(f"B{i}", str(value) if not isinstance(value, str) else "'" + value)
        if alias:
            sh.setAlias(f"B{i}", key)
    return sh


def _cyl(doc, name, r_expr, h_expr, x_expr, y_expr, z_expr="0"):
    c = doc.addObject("Part::Cylinder", name)
    c.setExpression("Radius", r_expr)
    c.setExpression("Height", h_expr)
    c.setExpression(".Placement.Base.x", x_expr)
    c.setExpression(".Placement.Base.y", y_expr)
    c.setExpression(".Placement.Base.z", z_expr)
    return c


def _finish(doc, body_tool, path):
    doc.recompute()
    doc.saveAs(path)
    App.closeDocument(doc.Name)


def base_plate(path):
    doc = App.newDocument("P501")
    _sheet(doc, PARAMS, [("Length", 120), ("Width", 80), ("Thickness", 8), ("HoleDia", 8.4), ("HoleInset", 12),
                         ("Density", 2700)])
    _sheet(doc, PLM, [("part_number", "P-501"), ("name", "Base plate"), ("material", "Al 6061-T6")], alias=False)
    box = doc.addObject("Part::Box", "Plate")
    for prop, alias in (("Length", "Length"), ("Width", "Width"), ("Height", "Thickness")):
        box.setExpression(prop, f"{PARAMS}.{alias}")
    holes = []
    for i, (x, y) in enumerate((("HoleInset", "HoleInset"), ("Length - Params.HoleInset", "HoleInset"),
                                ("HoleInset", "Width - Params.HoleInset"),
                                ("Length - Params.HoleInset", "Width - Params.HoleInset"))):
        holes.append(_cyl(doc, f"Hole{i + 1}", f"{PARAMS}.HoleDia / 2", f"{PARAMS}.Thickness",
                          f"{PARAMS}.{x}", f"{PARAMS}.{y}"))
    tools = doc.addObject("Part::MultiFuse", "Holes")
    tools.Shapes = holes
    body = doc.addObject("Part::Cut", "Body")
    body.Base, body.Tool = box, tools
    _finish(doc, body, path)


def angle_bracket(path):
    doc = App.newDocument("P502")
    _sheet(doc, PARAMS, [("Length", 50), ("Width", 30), ("Height", 40), ("Thickness", 5), ("HoleDia", 6.6),
                         ("Density", 2700)])
    _sheet(doc, PLM, [("part_number", "P-502"), ("name", "Angle bracket"), ("material", "Al 6061-T6")], alias=False)
    foot = doc.addObject("Part::Box", "Foot")
    foot.setExpression("Length", f"{PARAMS}.Length")
    foot.setExpression("Width", f"{PARAMS}.Width")
    foot.setExpression("Height", f"{PARAMS}.Thickness")
    web = doc.addObject("Part::Box", "Web")
    web.setExpression("Length", f"{PARAMS}.Thickness")
    web.setExpression("Width", f"{PARAMS}.Width")
    web.setExpression("Height", f"{PARAMS}.Height")
    angle = doc.addObject("Part::MultiFuse", "Angle")
    angle.Shapes = [foot, web]
    hole = _cyl(doc, "Hole", f"{PARAMS}.HoleDia / 2", f"{PARAMS}.Thickness", f"{PARAMS}.Length * 0.6",
                f"{PARAMS}.Width / 2")
    body = doc.addObject("Part::Cut", "Body")
    body.Base, body.Tool = angle, hole
    _finish(doc, body, path)


def spacer(path):
    doc = App.newDocument("P503")
    _sheet(doc, PARAMS, [("OuterDia", 16), ("InnerDia", 8.4), ("Length", 20), ("Density", 2700)])
    _sheet(doc, PLM, [("part_number", "P-503"), ("name", "Spacer tube"), ("material", "Al 6061-T6")], alias=False)
    outer = _cyl(doc, "Outer", f"{PARAMS}.OuterDia / 2", f"{PARAMS}.Length", "0", "0")
    inner = _cyl(doc, "Bore", f"{PARAMS}.InnerDia / 2", f"{PARAMS}.Length", "0", "0")
    body = doc.addObject("Part::Cut", "Body")
    body.Base, body.Tool = outer, inner
    _finish(doc, body, path)


def bolt(path):
    doc = App.newDocument("F501")
    _sheet(doc, PARAMS, [("ShankDia", 8), ("ShankLength", 30), ("HeadAcrossFlats", 13), ("HeadHeight", 5.3),
                         ("Density", 7850)])
    _sheet(doc, PLM, [("part_number", "F-501"), ("name", "Hex bolt M8x30"), ("material", "Steel 8.8")], alias=False)
    shank = _cyl(doc, "Shank", f"{PARAMS}.ShankDia / 2", f"{PARAMS}.ShankLength", "0", "0",
                 f"-{PARAMS}.ShankLength")
    head = doc.addObject("Part::Prism", "Head")
    head.Polygon = 6
    head.setExpression("Circumradius", f"{PARAMS}.HeadAcrossFlats / 2 / cos(30 deg)")
    head.setExpression("Height", f"{PARAMS}.HeadHeight")
    body = doc.addObject("Part::MultiFuse", "Body")
    body.Shapes = [shank, head]
    _finish(doc, body, path)


def assembly(folder, path):
    """The assembly links to the saved part documents; App::Link keeps relative paths, so a checked-out closure in
    one folder opens as it was released."""
    parts = {pn: App.openDocument(os.path.join(folder, f"{pn}.FCStd")) for pn in ("P-501", "P-502", "P-503", "F-501")}
    doc = App.newDocument("ASM500")
    doc.saveAs(path)                         # an external link needs its owner document saved first
    _sheet(doc, PLM, [("part_number", "ASM-500"), ("name", "Sensor mounting assembly"), ("material", "")], alias=False)
    asm = doc.addObject("App::Part", "Assembly")
    V, R = App.Vector, App.Rotation

    def link(name, pn, pos, rot=None):
        lk = doc.addObject("App::Link", name)
        lk.setLink(parts[pn].getObject("Body"))
        lk.Placement = App.Placement(V(*pos), rot or R())
        asm.addObject(lk)

    link("Plate", "P-501", (0, 0, 0))
    for i, (x, y) in enumerate(((12, 12), (108, 12), (12, 68), (108, 68))):
        link(f"Spacer{i + 1}", "P-503", (x, y, -20))
        link(f"Bolt{i + 1}", "F-501", (x, y, 8))
    link("BracketL", "P-502", (25, 25, 8))
    link("BracketR", "P-502", (95, 55, 8), R(V(0, 0, 1), 180))
    doc.recompute()
    doc.saveAs(path)
    App.closeDocument(doc.Name)
    for d in parts.values():
        App.closeDocument(d.Name)


def build_demo(folder):
    os.makedirs(folder, exist_ok=True)
    files = {}
    for pn, fn in (("P-501", base_plate), ("P-502", angle_bracket), ("P-503", spacer), ("F-501", bolt)):
        fn(os.path.join(folder, f"{pn}.FCStd"))
        files[pn] = f"{pn}.FCStd"
    assembly(folder, os.path.join(folder, "ASM-500.FCStd"))
    files["ASM-500"] = "ASM-500.FCStd"
    return {"files": files}


# ---------------------------------------------------------------------------------------------- reading
def _params(doc):
    sh = doc.getObject(PARAMS)
    out = {}
    if sh is None:
        return out
    for row in range(1, 100):
        key = _text(sh, f"A{row}")
        if not key:
            break
        try:
            out[key] = float(sh.get(f"B{row}"))
        except Exception:
            out[key] = _text(sh, f"B{row}")
    return out


def _attributes(doc):
    sh = doc.getObject(PLM)
    out = {}
    if sh is None:
        return out
    for row in range(1, 100):
        key = _text(sh, f"A{row}")
        if not key:
            break
        out[key] = _text(sh, f"B{row}")
    return out


def _shape(doc):
    body = doc.getObject("Body")
    if body is not None:
        return body.Shape
    asm = doc.getObject("Assembly")
    shapes = [Part.getShape(o) for o in asm.Group] if asm else []
    return Part.makeCompound([s for s in shapes if not s.isNull()])


def _errors(doc):
    return [f"{o.Name}: {o.State}" for o in doc.Objects if "Invalid" in o.State or "Error" in str(o.State)]


def summary(path):
    doc = App.openDocument(path)
    try:
        doc.recompute()
        shape = _shape(doc)
        params = _params(doc)
        density = params.get("Density")
        bb = shape.BoundBox
        out = {"file": os.path.basename(path), "kind": "assembly" if doc.getObject("Assembly") else "part",
               "attributes": _attributes(doc), "parameters": params,
               "volume_mm3": round(shape.Volume, 3),
               "bbox_mm": [round(bb.XLength, 3), round(bb.YLength, 3), round(bb.ZLength, 3)],
               "errors": _errors(doc)}
        if density:
            out["mass_kg"] = round(shape.Volume * 1e-9 * density, 5)
        return out
    finally:
        _close_all()


def set_parameters(path, values):
    doc = App.openDocument(path)
    try:
        sh = doc.getObject(PARAMS)
        known = _params(doc)
        unknown = sorted(set(values) - set(known))
        if unknown:
            return {"ok": False, "error": f"unknown parameters {unknown}; the model has {sorted(known)}"}
        for row in range(1, 100):
            key = _text(sh, f"A{row}")
            if not key:
                break
            if key in values:
                sh.set(f"B{row}", str(float(values[key])))
        doc.recompute()
        errors = _errors(doc)
        if errors or _shape(doc).isNull() or not _shape(doc).isValid():
            return {"ok": False, "error": "the model does not regenerate with these values", "details": errors}
        doc.save()
        return {"ok": True}
    finally:
        _close_all()


def export_step(path, out):
    import Import
    doc = App.openDocument(path)
    try:
        doc.recompute()
        obj = doc.getObject("Body") or doc.getObject("Assembly")
        Import.export([obj], out)
        return {"file": os.path.basename(out)}
    finally:
        _close_all()


def tessellate(path, out, tolerance=0.4):
    doc = App.openDocument(path)
    try:
        doc.recompute()
        verts, faces = _shape(doc).tessellate(tolerance)
        with open(out, "w") as f:
            json.dump({"v": [[round(p.x, 3), round(p.y, 3), round(p.z, 3)] for p in verts], "f": faces}, f)
        return {"triangles": len(faces)}
    finally:
        _close_all()


def components(path):
    """The assembly's component files and quantities, and each component's PLM part number (from its PLM sheet)."""
    doc = App.openDocument(path)
    try:
        asm = doc.getObject("Assembly")
        counts, paths = {}, {}
        for o in asm.Group if asm else []:
            target = o.getLinkedObject(True) if o.TypeId == "App::Link" else None
            if target is None:
                continue
            fname = os.path.basename(target.Document.FileName)
            counts[fname] = counts.get(fname, 0) + 1
            paths[fname] = target.Document.FileName
    finally:
        _close_all()
    info = {}
    for fname, full in paths.items():            # linked documents load partially: read each one in full
        d = App.openDocument(full)
        try:
            info[fname] = _attributes(d).get("part_number")
        finally:
            _close_all()
    return {"components": [{"file": f, "part_number": info[f], "qty": n} for f, n in sorted(counts.items())]}


def _close_all():
    for name in list(App.listDocuments()):
        App.closeDocument(name)


OPS = {"build_demo": build_demo, "summary": summary, "set_parameters": set_parameters, "export_step": export_step,
       "tessellate": tessellate, "components": components}


def main():
    req = json.load(open(os.environ["SOR_CAD_REQUEST"], encoding="utf-8"))
    try:
        out = {"ok": True, "result": OPS[req["op"]](**req.get("args", {}))}
    except Exception as e:
        out = {"ok": False, "error": f"{type(e).__name__}: {e}", "trace": traceback.format_exc()[-1500:]}
    with open(os.environ["SOR_CAD_RESPONSE"], "w", encoding="utf-8") as f:
        json.dump(out, f)


main()
