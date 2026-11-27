# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""The FreeCAD adapter (reference implementation of agenthost.cad.CadAdapter).

FreeCAD runs headless (`freecadcmd`), one fresh process per operation, with adapters/freecad_worker.py: the request
and the answer are JSON files. Concept mapping: named parameters are the aliased cells of a spreadsheet "Params";
PLM attributes are the rows of a spreadsheet "PLM"; the solid is "Body"; an assembly is an App::Part "Assembly" of
App::Link components (relative links, so a checked-out closure opens in any folder).

  FREECADCMD: SOR_FREECADCMD, or FreeCAD 1.x in its default Windows folder, or `freecadcmd` on PATH.
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
import zipfile

from ..cad import CadAdapter, CadError

WORKER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "freecad_worker.py")
XLINK = re.compile(rb'<XLink\s+file="([^"]*)"')
BARE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$")
# What freecadcmd inherits from the host: enough to run, nothing else (no API keys, no tokens).
ENV_KEEP = ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH", "APPDATA", "LOCALAPPDATA", "USERPROFILE", "HOME",
            "HOMEDRIVE", "HOMEPATH", "PROGRAMDATA", "LANG", "LC_ALL", "XDG_RUNTIME_DIR")
CANDIDATES = [r"C:\Program Files\FreeCAD 1.1\bin\freecadcmd.exe", r"C:\Program Files\FreeCAD 1.0\bin\freecadcmd.exe",
              "/usr/bin/freecadcmd", "/Applications/FreeCAD.app/Contents/Resources/bin/freecadcmd"]


class FreeCadAdapter(CadAdapter):
    name = "FreeCAD"
    formats = ("fcstd",)

    def __init__(self):
        self._exe, self._version = None, None

    def exe(self):
        if self._exe is None:
            explicit = os.environ.get("SOR_FREECADCMD")
            self._exe = explicit or next((c for c in CANDIDATES if os.path.exists(c)), None) \
                or shutil.which("freecadcmd") or shutil.which("FreeCADCmd") or ""
        return self._exe

    def available(self):
        return bool(self.exe())

    def version(self):
        if self._version is None:
            try:
                out = subprocess.run([self.exe(), "--version"], capture_output=True, text=True, timeout=60).stdout
                self._version = "freecad@" + out.split()[1] if out.startswith("FreeCAD") else "freecad@unknown"
            except Exception:
                self._version = "freecad@unknown"
        return self._version

    @staticmethod
    def links(path):
        """File names a FreeCAD document links to (App::Link and other external links), from its Document.xml."""
        try:
            with zipfile.ZipFile(path) as z:
                xml = z.read("Document.xml")
        except (zipfile.BadZipFile, KeyError, OSError) as e:
            raise CadError(f"{os.path.basename(path)} is not a FreeCAD document ({type(e).__name__})")
        return sorted({m.decode("utf-8", "replace") for m in XLINK.findall(xml) if m})

    def confine(self, path):
        """Refuse a model whose links leave its folder: every linked file must be a bare file name already beside it
        (else FreeCAD would open any file on disk, a sibling workspace, or a network share). Checked recursively."""
        folder, seen, todo = os.path.dirname(os.path.abspath(path)), set(), [os.path.basename(path)]
        while todo:
            name = todo.pop()
            if name in seen:
                continue
            seen.add(name)
            for link in self.links(os.path.join(folder, name)):
                if not BARE.match(link) or ".." in link:
                    raise CadError(f"{name} links to a file outside its folder ({link!r}); only files beside it are "
                                   f"allowed")
                if not os.path.isfile(os.path.join(folder, link)):
                    raise CadError(f"{name} links to {link}, which is not beside it")
                todo.append(link)

    def _run(self, op, timeout=300, **args):
        if not self.available():
            raise CadError("FreeCAD (freecadcmd) is not installed")
        cwd = None
        args = {key: os.path.abspath(v) if key in ("path", "out", "folder") and isinstance(v, str) else v
                for key, v in args.items()}
        if args.get("path"):
            self.confine(args["path"])
            cwd = os.path.dirname(os.path.abspath(args["path"]))
        tmp = tempfile.mkdtemp(prefix="sor-cad-")
        try:
            req, resp = os.path.join(tmp, "req.json"), os.path.join(tmp, "resp.json")
            with open(req, "w", encoding="utf-8") as f:
                json.dump({"op": op, "args": args}, f)
            env = {key: value for key, value in os.environ.items() if key.upper() in ENV_KEEP}
            env.update(SOR_CAD_REQUEST=req, SOR_CAD_RESPONSE=resp)
            proc = subprocess.run([self.exe(), WORKER], env=env, cwd=cwd, capture_output=True, text=True,
                                  timeout=timeout, encoding="utf-8", errors="replace")
            if not os.path.exists(resp):
                raise CadError(f"FreeCAD ended without an answer (exit {proc.returncode}): {proc.stdout[-300:]}")
            with open(resp, encoding="utf-8") as f:
                out = json.load(f)
            if not out["ok"]:
                raise CadError(out["error"])
            return out["result"]
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    # ------------------------------------------------------------------ the contract
    def summary(self, path):
        return self._run("summary", path=path)

    def set_parameters(self, path, values):
        out = self._run("set_parameters", path=path, values=values)
        if not out.get("ok"):
            raise CadError(out.get("error", "not regenerated") + (f": {out['details']}" if out.get("details") else ""))

    def components(self, path):
        return self._run("components", path=path)["components"]

    def export(self, path, fmt, out):
        if fmt != "step":
            raise CadError(f"the FreeCAD adapter exports step, not {fmt}")
        self._run("export_step", path=path, out=out)

    def tessellate(self, path, out):
        self._run("tessellate", path=path, out=out)

    # ------------------------------------------------------------------ demo models (reference adapter only)
    def build_demo(self, folder):
        return self._run("build_demo", folder=folder)["files"]
