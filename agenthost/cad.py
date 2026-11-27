# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""CAD integration core, independent of any CAD tool (docs/18 in the research workspace).

Every customer runs different CAD (NX, Creo, SOLIDWORKS, CATIA, Inventor, Onshape, FreeCAD...). Nothing above this
module knows which: agents call CAD-neutral tools (agenthost/cad_tools.py), the tools pick a CadAdapter by the model's
file format, and the adapter drives its CAD tool headless through typed operations, never arbitrary code.

An adapter maps its tool's concepts onto one contract:
- named parameters an agent may edit (FreeCAD spreadsheet aliases, NX expressions, SOLIDWORKS global variables,
  Creo parameters, Inventor user parameters, Onshape variables);
- attributes the PLM maps (FreeCAD PLM sheet, NX attributes, SOLIDWORKS custom properties, Inventor iProperties),
  translated to PLM property names by the configured attribute map;
- measurements (volume, mass, bounding box), regeneration errors, assembly components (file + quantity);
- exports (STEP, ...), and a tessellation the core renders into a preview image.

Configuration (deployment, per customer), JSON in SOR_CAD_CONFIG or the defaults below:
  {"adapters": ["agenthost.adapters.freecad:FreeCadAdapter"],
   "attribute_map": {"part_number": "part_number", "name": "name", "material": "material"}}
"""
import importlib
import json
import math
import os
import struct
import zlib

DEFAULT_CONFIG = {"adapters": ["agenthost.adapters.freecad:FreeCadAdapter"],
                  "attribute_map": {"part_number": "part_number", "name": "name", "material": "material"}}


class CadError(Exception):
    pass


class CadAdapter:
    """The contract a CAD tool's adapter implements. Paths are files in an agent's workspace or a fixture folder."""
    name = "abstract"
    formats = ()                      # file formats (extensions, lower case) whose models this adapter owns

    def available(self):              # is the CAD tool installed and runnable here?
        raise NotImplementedError

    def version(self):                # "tool@version", the recipe's tool id
        raise NotImplementedError

    def summary(self, path):          # {kind, parameters, attributes (CAD names), volume_mm3, mass_kg?, bbox_mm, errors}
        raise NotImplementedError

    def set_parameters(self, path, values):   # regenerate; raise CadError if a name is unknown or it fails
        raise NotImplementedError

    def components(self, path):       # [{file, part_number (CAD attribute), qty}]
        raise NotImplementedError

    def export(self, path, fmt, out):  # write a derived file (e.g. fmt "step")
        raise NotImplementedError

    def tessellate(self, path, out):  # write {"v": [[x,y,z]...], "f": [[a,b,c]...]} for the preview renderer
        raise NotImplementedError


# ---------------------------------------------------------------------------------------------- registry
_config, _adapters = None, None


def config():
    global _config
    if _config is None:
        raw = os.environ.get("SOR_CAD_CONFIG")
        _config = dict(DEFAULT_CONFIG, **(json.load(open(raw, encoding="utf-8")) if raw else {}))
    return _config


def adapters():
    """The configured adapters, loaded by 'module:Class' name (a customer adds theirs without changing this code)."""
    global _adapters
    if _adapters is None:
        _adapters = []
        for spec in config()["adapters"]:
            mod, cls = spec.split(":")
            _adapters.append(getattr(importlib.import_module(mod), cls)())
    return _adapters


def adapter_for(path_or_format):
    fmt = os.path.splitext(path_or_format)[1].lstrip(".").lower() if "." in path_or_format else path_or_format.lower()
    for a in adapters():
        if fmt in a.formats:
            if not a.available():
                raise CadError(f"the {a.name} adapter for .{fmt} models is configured but its CAD tool is not installed")
            return a
    raise CadError(f"no CAD adapter is configured for .{fmt} models")


def available():
    """True if at least one configured adapter can run here (then agents get the CAD tools)."""
    return any(a.available() for a in adapters())


def to_plm(attributes):
    """CAD attribute names to PLM property names, by the configured attribute map."""
    amap = config()["attribute_map"]
    return {plm: attributes.get(cad_name) for plm, cad_name in amap.items() if attributes.get(cad_name) not in (None, "")}


# ---------------------------------------------------------------------------------------------- preview render
def render_png(tess_path, png_path, width=640, height=480, azimuth=-35.0, elevation=28.0):
    """A shaded isometric preview from any adapter's tessellation, rasterized here (z-buffer, flat shading)."""
    with open(tess_path) as f:
        mesh = json.load(f)
    v, faces = mesh["v"], mesh["f"]
    if not v or not faces:
        raise CadError("the model has no geometry to render")
    az, el = math.radians(azimuth), math.radians(elevation)
    ca, sa, ce, se = math.cos(az), math.sin(az), math.cos(el), math.sin(el)

    def view(p):                                     # rotate about z, then tilt toward the viewer
        x, y, z = p
        x1, y1 = x * ca - y * sa, x * sa + y * ca
        return x1, y1 * se + z * ce, -y1 * ce + z * se   # screen x, screen y, depth (bigger = nearer)
    pv = [view(p) for p in v]
    xs, ys = [p[0] for p in pv], [p[1] for p in pv]
    span = max(max(xs) - min(xs), max(ys) - min(ys)) or 1.0
    scale = 0.86 * min(width, height) / span
    cx, cy = (max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2
    sp = [((p[0] - cx) * scale + width / 2, height / 2 - (p[1] - cy) * scale, p[2]) for p in pv]
    zbuf = [[-1e18] * width for _ in range(height)]
    bg = (246, 248, 251)
    img = [[bg] * width for _ in range(height)]
    light = (0.35, 0.55, 0.76)
    for a, b, c in faces:
        (x0, y0, z0), (x1, y1, z1), (x2, y2, z2) = sp[a], sp[b], sp[c]
        area = (x1 - x0) * (y2 - y0) - (x2 - x0) * (y1 - y0)
        if abs(area) < 1e-9:
            continue
        p0, p1, p2 = pv[a], pv[b], pv[c]
        ux, uy, uz = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
        wx, wy, wz = p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2]
        nx, ny, nz = uy * wz - uz * wy, uz * wx - ux * wz, ux * wy - uy * wx
        n = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
        lum = abs(nx * light[0] + ny * light[1] + nz * light[2]) / n
        shade = 0.30 + 0.70 * lum
        col = (int(70 + 120 * shade), int(95 + 125 * shade), int(130 + 120 * shade))
        minx, maxx = max(0, int(min(x0, x1, x2))), min(width - 1, int(max(x0, x1, x2)) + 1)
        miny, maxy = max(0, int(min(y0, y1, y2))), min(height - 1, int(max(y0, y1, y2)) + 1)
        for py in range(miny, maxy + 1):
            row, zrow = img[py], zbuf[py]
            for px in range(minx, maxx + 1):
                qx, qy = px + 0.5, py + 0.5
                w0 = ((x1 - qx) * (y2 - qy) - (x2 - qx) * (y1 - qy)) / area
                w1 = ((x2 - qx) * (y0 - qy) - (x0 - qx) * (y2 - qy)) / area
                w2 = 1 - w0 - w1
                if w0 < 0 or w1 < 0 or w2 < 0:
                    continue
                z = w0 * z0 + w1 * z1 + w2 * z2
                if z > zrow[px]:
                    zrow[px] = z
                    row[px] = col
    raw = b"".join(b"\x00" + bytes(c for px in row for c in px) for row in img)

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))
    with open(png_path, "wb") as f:
        f.write(png)
    return png_path


def preview(model_path, png_path, **kw):
    """Ask the model's adapter for a tessellation, then render the preview image."""
    tess = png_path + ".tess.json"
    adapter_for(model_path).tessellate(model_path, tess)
    try:
        return render_png(tess, png_path, **kw)
    finally:
        os.remove(tess)


# ---------------------------------------------------------------------------------------------- demo fixtures
def build_fixtures(folder):
    """The demo assembly's models (built with the FreeCAD reference adapter), STEP files, previews and a manifest of
    what the CAD tool measured. The demo record is built from these files and needs no CAD tool."""
    from .adapters.freecad import FreeCadAdapter
    fc = FreeCadAdapter()
    folder = os.path.abspath(folder)              # links are stored relative to the assembly file
    os.makedirs(folder, exist_ok=True)
    built = fc.build_demo(folder)
    manifest = {"tool": fc.version(), "items": {}}
    for pn, fname in built.items():
        model = os.path.join(folder, fname)
        info = fc.summary(model)
        fc.export(model, "step", os.path.join(folder, f"{pn}.step"))
        preview(model, os.path.join(folder, f"{pn}.png"))
        if info["kind"] == "assembly":
            info["components"] = fc.components(model)
        manifest["items"][pn] = info
    with open(os.path.join(folder, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=1)
    return manifest


if __name__ == "__main__":
    import sys
    if len(sys.argv) == 3 and sys.argv[1] == "fixtures":
        print(json.dumps(build_fixtures(sys.argv[2]), indent=1)[:2000])
    else:
        print("usage: python -m agenthost.cad fixtures <folder>")
