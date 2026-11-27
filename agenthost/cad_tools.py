# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""CAD tools for agent runs: a typed MCP surface over the CAD worker, executed by the agent host (docs/18 §6).

The agent sees these beside the engine's tools, through the same bridge, under the same run: every call lands in the
activity stream, counts against the run's limits and stops with it. The tools hold no authority of their own:
- check-out asks the engine for the edit lease (authorized against the agent's capability) and reads the model and, for
  an assembly, its referenced component files through the engine's mediated file read;
- model operations act only on files inside the run's workspace, named by file name (no paths);
- upload stores bytes in the vault (possession, not authority); only a change set the engine accepts and a person
  signs puts a file into the record.
No arbitrary code: the CAD tool is driven through typed operations on the model's named parameters. The tools are
CAD-neutral: each call goes to the adapter configured for the model's file format (agenthost/cad.py).
"""
import os
import re

from . import cad

NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$")
S = {"type": "string"}


def _tool(name, description, props=None, required=()):
    return {"name": name, "description": description,
            "input_schema": {"type": "object", "additionalProperties": False, "properties": props or {},
                             "required": list(required)}}


TOOLS = [
    _tool("cad_checkout", "Check out an item's native CAD model for editing: takes the exclusive edit lease and puts "
                          "the model (and, for an assembly, the component files it references, read-only) into your "
                          "workspace. Returns the workspace file name.",
          {"representation": S}, ["representation"]),
    _tool("cad_model", "Read a model in your workspace: its named parameters (edit only these), PLM attributes, mass, "
                       "bounding box, volume and any regeneration errors.", {"file": S}, ["file"]),
    _tool("cad_set_parameters", "Change named parameters of a model in your workspace and regenerate it. Refused if a "
                                "name is unknown or the model does not regenerate. Returns the regenerated model.",
          {"file": S, "parameters": {"type": "object"}}, ["file", "parameters"]),
    _tool("cad_components", "List an assembly model's component files and quantities (for sync_cad_structure).",
          {"file": S}, ["file"]),
    _tool("cad_export_step", "Export a workspace model to STEP (a rendition). Returns the STEP file name and recipe.",
          {"file": S}, ["file"]),
    _tool("cad_preview", "Render a preview image (PNG) of a workspace model (a rendition). Returns its name and recipe.",
          {"file": S}, ["file"]),
    _tool("cad_upload", "Upload a workspace file to the vault. Returns its content hash, to use in update_file or "
                        "attach_file. Uploading changes nothing in the record by itself.", {"file": S}, ["file"]),
    _tool("cad_cancel_checkout", "Give up the edit lease on a representation without checking in.",
          {"representation": S}, ["representation"]),
]


class CadSession:
    """One run's workspace and leases."""

    def __init__(self, host, run):
        self.host, self.run = host, run
        self.dir = os.path.join(host.workspace_root, run.id.replace(":", "_"))
        os.makedirs(self.dir, exist_ok=True)
        self.leases = set()

    def _path(self, name):
        if not isinstance(name, str) or not NAME.match(name) or ".." in name:
            raise cad.CadError("name a file in your workspace by its file name (no folders)")
        return os.path.join(self.dir, name)

    def execute(self, tool, args):
        from sor import enterprise as EN
        k, run, lock = self.host.k, self.run, self.host.lock
        if tool == "cad_checkout":
            return self._checkout(args["representation"])
        if tool == "cad_model":
            return self._summary(args["file"])
        if tool == "cad_set_parameters":
            path = self._path(args["file"])
            cad.adapter_for(path).set_parameters(path, args.get("parameters") or {})
            return dict(self._summary(args["file"]), regenerated=True)
        if tool == "cad_components":
            path = self._path(args["file"])
            return {"components": cad.adapter_for(path).components(path)}
        if tool == "cad_export_step":
            path, stem = self._path(args["file"]), os.path.splitext(args["file"])[0]
            adapter = cad.adapter_for(path)
            adapter.export(path, "step", self._path(stem + ".step"))
            return {"file": stem + ".step", "recipe": f"{adapter.version()} export_step"}
        if tool == "cad_preview":
            path, stem = self._path(args["file"]), os.path.splitext(args["file"])[0]
            cad.preview(path, self._path(stem + ".png"))
            return {"file": stem + ".png", "recipe": f"{cad.adapter_for(path).version()} preview"}
        if tool == "cad_upload":
            with open(self._path(args["file"]), "rb") as f:
                data = f.read()
            with lock:
                digest = EN.put_blob(k, data, "application/octet-stream", principal=run.agent)
            return {"file": args["file"], "content_hash": digest, "size": len(data)}
        if tool == "cad_cancel_checkout":
            with lock:
                EN.release_lease(k, run.agent, args["representation"])
            self.leases.discard(args["representation"])
            return {"representation": args["representation"], "lease": "released"}
        raise cad.CadError(f"unknown CAD tool {tool}")

    def _checkout(self, rep_ref):
        """Lease, then the model and its referenced component files. If anything fails the lease is given back at
        once (a failed check-out must not lock the model for an hour), and two files with one name are refused
        (FreeCAD would resolve a link to the wrong file)."""
        from sor import enterprise as EN
        k, run, lock = self.host.k, self.run, self.host.lock
        with lock:
            lease = EN.acquire_lease(k, run.agent, rep_ref, ttl_s=3600, capability=run.token)
        rep = lease["representation"]
        fresh = rep not in self.leases
        self.leases.add(rep)
        try:
            with lock:
                f = EN.get_file(k, run.agent, rep)
                view = k.view()
                owner = view.props(rep, record=False)["of"]
                record = k.get_entity(run.agent, owner)["props"]
                refs = next((r.get("references") or [] for r in EN.representations_of(view, owner) if r["id"] == rep), [])
                files = [(f["name"], f["bytes"])] + [(rf["name"], rf["bytes"]) for rf in
                                                     (EN.get_file(k, run.agent, ref["representation"]) for ref in refs)]
            names = [n for n, _ in files]
            dup = sorted({n for n in names if names.count(n) > 1})
            if dup:
                raise cad.CadError(f"the model and its references share file names {dup}; they cannot sit side by side")
            for name, data in files:                  # the closure, read-only, beside the model
                with open(self._path(name), "wb") as out:
                    out.write(data)
            model = self._summary(f["name"])
        except Exception:
            if fresh:
                with lock:
                    EN.release_lease(k, run.agent, rep)
                self.leases.discard(rep)
            raise
        drift = {key: {"model": value, "record": record.get(key)} for key, value in model["plm_attributes"].items()
                 if record.get(key) is not None and str(record.get(key)) != str(value)}
        return {"file": f["name"], "representation": rep, "content_hash": f["content_hash"],
                "lease_expires": lease["expires"], "references_fetched": names[1:], "adapter": model["adapter"],
                "attribute_drift": drift}

    def _summary(self, name):
        """The adapter's reading of a model, with its CAD attributes translated to PLM property names."""
        path = self._path(name)
        adapter = cad.adapter_for(path)
        out = adapter.summary(path)
        out["plm_attributes"] = cad.to_plm(out.get("attributes") or {})
        out["adapter"] = adapter.version()
        return out

    def close(self):
        """When a run ends, its leases go (the record keeps what was committed)."""
        from sor import enterprise as EN
        for rep in list(self.leases):
            try:
                with self.host.lock:
                    EN.release_lease(self.host.k, self.run.agent, rep)
            except Exception:
                pass
        self.leases.clear()
        import shutil                                 # the workspace goes too: the record has what was checked in
        shutil.rmtree(self.dir, ignore_errors=True)
