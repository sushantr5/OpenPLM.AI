# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""A designer's CAD workspace, checked out from and checked in to the system of record (docs/18 §8).

CAD-neutral. A CAD tool's connector supplies a session object that knows its own documents:
  tool()                       "freecad@1.1.3": the recipe's tool id
  extension                    native file extension, e.g. ".FCStd"
  native_format                the record's format name, e.g. "fcstd"
  save_modified(folder)        save the open documents of this folder that have unsaved changes
  info(path)                   {kind: part|assembly, attributes: {CAD name: value}, mass_kg?, components:
                                [{file, part_number, qty}] (assemblies)}
  export_step(path, out)       a STEP rendition
  preview(path, out)           a PNG preview rendition
Everything else is here, once for every CAD tool:
- check-out takes the engine's edit lease on the item's native model and downloads it; an assembly's referenced
  component files come along read-only (a component the designer has checked out keeps its local edits);
- check-in finds what changed (and new models whose part numbers the record does not have yet), saves, exports and
  renders renditions, uploads, and drafts ONE change set: files, measured masses with provenance, attributes, the
  assembly's file references (CAD closure) and BOM, and optionally the releases (children first). It dry-runs and
  submits it for signature. Nothing enters the record before a person with authority signs;
- commit (after the signatures) makes it real and gives the leases back.
The workspace remembers what it checked out in .sor-workspace.json beside the files.
"""
import hashlib
import json
import os
import tempfile

from .client import ApiError

STATE = ".sor-workspace.json"
MEDIA = {"step": "model/step", "png": "image/png"}


def sha256(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


class CheckInError(Exception):
    pass


class Workspace:
    def __init__(self, client, folder, cad, attribute_map=None, log=print):
        self.client, self.folder, self.cad, self.log = client, os.path.abspath(folder), cad, log
        self.amap = attribute_map or {"part_number": "part_number", "name": "name", "material": "material"}
        os.makedirs(self.folder, exist_ok=True)
        self.state = self._load()

    # ------------------------------------------------------------------ state
    def _load(self):
        try:
            with open(os.path.join(self.folder, STATE), encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {"files": {}, "pending": None}

    def _save(self):
        with open(os.path.join(self.folder, STATE), "w", encoding="utf-8") as f:
            json.dump(self.state, f, indent=1)

    def path(self, name):
        return os.path.join(self.folder, name)

    def plm(self, attributes):
        return {plm: attributes.get(cad) for plm, cad in self.amap.items() if attributes.get(cad) not in (None, "")}

    # ------------------------------------------------------------------ check-out
    def _native(self, item):
        native = [f for f in item.get("files") or [] if f["role"] == "native" and f["format"] == self.cad.native_format]
        if not native:
            raise CheckInError(f"{item['part_number']} has no {self.cad.native_format} model in the record")
        return native[0]

    def checkout(self, part_number, edit=True):
        """Edit: take the lease, then download. Read-only: download only. Returns what landed in the workspace."""
        item = self.client.item(part_number)
        native = self._native(item)
        lease = self.client.lease(native["id"]) if edit else None
        name = native["name"]
        mine = self.state["files"].get(name, {})
        if mine.get("mode") == "edit" and os.path.exists(self.path(name)) and sha256(self.path(name)) != mine["record_hash"]:
            self.log(f"{name}: keeping your local changes")
        else:
            data, _ = self.client.download(native["id"])
            with open(self.path(name), "wb") as f:
                f.write(data)
        self.state["files"][name] = {"item": part_number, "representation": native["id"], "mode": "edit" if edit else
                                     "read", "record_hash": native["content_hash"],
                                     "lease_expires": lease and lease["expires"]}
        fetched = []
        for ref in native.get("references") or []:          # an assembly's component files, read-only
            if ref.get("hidden"):
                raise CheckInError(f"{name} references a file you may not read; ask its owner")
            data, fname = self.client.download(ref["representation"])
            st = self.state["files"].get(fname, {})
            if st.get("mode") == "edit":
                self.log(f"{fname}: checked out by you, keeping your copy")
                continue
            with open(self.path(fname), "wb") as f:
                f.write(data)
            self.state["files"][fname] = {"item": st.get("item"), "representation": ref["representation"], "mode": "read",
                                          "record_hash": ref["content_hash"], "lease_expires": None}
            fetched.append(fname)
        self._save()
        self.log(f"{'Checked out' if edit else 'Opened read-only'} {part_number} ({name})"
                 + (f" with {len(fetched)} component files" if fetched else ""))
        return {"file": name, "mode": "edit" if edit else "read", "lease": lease, "components": fetched}

    def cancel(self, name):
        st = self.state["files"].get(name)
        if st and st["mode"] == "edit":
            self.client.unlease(st["representation"])
            st["mode"] = "read"
            self._save()

    # ------------------------------------------------------------------ status
    def status(self):
        rows = []
        known = self.state["files"]
        for name in sorted(os.listdir(self.folder)):
            if not name.lower().endswith(self.cad.extension.lower()):
                continue
            st = known.get(name)
            local = sha256(self.path(name))
            if st is None:
                rows.append({"file": name, "state": "new", "modified": True})
            else:
                rows.append({"file": name, "state": "checked out" if st["mode"] == "edit" else "read-only",
                             "modified": local != st["record_hash"], "item": st.get("item")})
        return rows

    # ------------------------------------------------------------------ check-in
    def _models(self):
        """What goes in: checked-out models that changed, and new models (a part number the record lacks)."""
        out = []
        for name in sorted(os.listdir(self.folder)):
            if not name.lower().endswith(self.cad.extension.lower()):
                continue
            st, path = self.state["files"].get(name), self.path(name)
            if st and (st["mode"] != "edit" or sha256(path) == st["record_hash"]):
                if st["mode"] == "read" and sha256(path) != st["record_hash"]:
                    raise CheckInError(f"{name} changed but is read-only: check it out first")
                continue
            self.log(f"{name}: reading the model")
            info = self.cad.info(path)
            pn = self.plm(info.get("attributes") or {}).get("part_number")
            if not pn:
                raise CheckInError(f"{name} has no part number in its PLM attributes")
            if st is None and self.client.exists(pn):
                raise CheckInError(f"{name} is new here but {pn} exists in the record: check {pn} out instead")
            out.append({"file": name, "path": path, "info": info, "part_number": pn, "new": st is None,
                        "hash": sha256(path), "state": st})
        # parts before the assemblies that reference them
        return sorted(out, key=lambda m: (m["info"]["kind"] == "assembly", m["file"]))

    def checkin(self, change, purpose, release=True, program=None):
        if self.state.get("pending"):
            raise CheckInError(f"check-in {self.state['pending']['change_set']} is still open: commit or abandon it")
        self.cad.save_modified(self.folder)
        models = self._models()
        if not models:
            raise CheckInError("nothing changed")
        tool, out_dir = self.cad.tool(), tempfile.mkdtemp(prefix="sor-out-")
        for m in models:                                    # renditions, then everything into the vault
            stem = os.path.splitext(m["file"])[0]
            m["step"], m["png"] = os.path.join(out_dir, stem + ".step"), os.path.join(out_dir, stem + ".png")
            self.cad.export_step(m["path"], m["step"])
            self.cad.preview(m["path"], m["png"])
            for key, path, media in (("native_hash", m["path"], "application/octet-stream"),
                                     ("step_hash", m["step"], MEDIA["step"]), ("png_hash", m["png"], MEDIA["png"])):
                with open(path, "rb") as f:
                    m[key] = self.client.upload(f.read(), media)["content_hash"]
            self.log(f"{m['file']}: exported STEP and preview, uploaded 3 files")
        if program is None:
            program = next((self.client.item(s["item"]).get("props", {}).get("program")
                            for s in self.state["files"].values() if s["mode"] == "edit" and s.get("item")), None)
        cs = self.client.post("/api/changesets", {"purpose": purpose, "change": change})["change_set"]
        self.log(f"Change set {cs} opened under {change}")
        created_rep, intents = {}, []

        def apply(intent, params):
            out = self.client.post(f"/api/changesets/{cs}/intents", {"intent": intent, "params": params})
            intents.append(intent)
            what = params.get("part_number") or params.get("definition") or params.get("entity") or                 params.get("name") or ""
            if intent == "update_file":
                what = next((n for n, st in self.state["files"].items() if st["representation"] ==
                             params["representation"]), "rendition")
            extra = {"accept_extracted_properties": lambda: f" mass {params['properties']['mass']['value']} kg",
                     "sync_cad_structure": lambda: " BOM " + ", ".join(f"{c['child']}x{c['qty']}"
                                                                      for c in params["components"])}
            self.log(f"  + {intent} {what}{extra.get(intent, lambda: '')()}")
            return out.get("created") or []

        for m in models:
            info, pn = m["info"], m["part_number"]
            refs, comps = None, None
            if info["kind"] == "assembly":
                refs, comps = [], []
                for c in info.get("components") or []:
                    st = self.state["files"].get(c["file"])
                    rep = created_rep.get(c["file"]) or (st and st["representation"])
                    if not rep:
                        raise CheckInError(f"{m['file']} uses {c['file']}, which is neither in the record nor new here")
                    refs.append({"representation": rep, "content_hash": sha256(self.path(c["file"]))})
                    comps.append({"child": c["part_number"], "qty": c["qty"]})
            attrs = {k: v for k, v in self.plm(info.get("attributes") or {}).items() if k != "part_number"}
            rendition = {"step": (m["step_hash"], f"{tool} export_step"), "png": (m["png_hash"], f"{tool} preview")}
            if m["new"]:
                apply("create_part", {"type": "Assembly" if info["kind"] == "assembly" else "MechanicalPart",
                                      "part_number": pn, "program": program, "assertions": attrs})
                params = {"entity": pn, "content_hash": m["native_hash"], "format": self.cad.native_format,
                          "role": "native", "name": m["file"], "relationship": "specification"}
                if refs:
                    params["references"] = refs
                created = apply("attach_file", params)
                created_rep[m["file"]] = next(c["id"] for c in created if c["type"] == "Representation")
                for fmt, (digest, recipe) in rendition.items():
                    apply("attach_file", {"entity": pn, "content_hash": digest, "format": fmt, "role": "rendition",
                                          "name": f"{pn}.{fmt}", "derived_from": [m["native_hash"]], "recipe": recipe})
            else:
                record = self.client.item(pn)
                params = {"representation": m["state"]["representation"], "content_hash": m["native_hash"]}
                if refs is not None:
                    params["references"] = refs
                apply("update_file", params)
                for fmt, (digest, recipe) in rendition.items():
                    rep = next((f["id"] for f in record.get("files") or [] if f["role"] == "rendition"
                                and f["format"] == fmt), None)
                    if rep:
                        apply("update_file", {"representation": rep, "content_hash": digest,
                                              "derived_from": [m["native_hash"]], "recipe": recipe})
                    else:
                        apply("attach_file", {"entity": pn, "content_hash": digest, "format": fmt, "role": "rendition",
                                              "name": f"{pn}.{fmt}", "derived_from": [m["native_hash"]],
                                              "recipe": recipe})
                changed = {k: v for k, v in attrs.items() if str(record.get("props", {}).get(k)) != str(v)}
                if changed:
                    apply("set_attributes", {"entity": pn, "assertions": changed,
                                             "citations": {k: f"model {m['native_hash'][:12]}" for k in changed}})
            if info.get("mass_kg") is not None:
                apply("accept_extracted_properties", {"definition": pn, "derived_from": m["native_hash"], "tool": tool,
                                                      "properties": {"mass": {"value": info["mass_kg"], "unit": "kg"}}})
            if comps is not None:
                apply("sync_cad_structure", {"definition": pn, "components": comps})
        if release:
            for m in models:                                   # children first: parents pin what was just released
                apply("release", {"definition": m["part_number"]})
        dr = self.client.post(f"/api/changesets/{cs}/dry-run")
        result = {"change_set": cs, "state": dr["state"], "findings": dr.get("findings") or [], "intents": intents,
                  "files": [m["file"] for m in models]}
        if dr["state"] == "Proposed":
            sub = self.client.post(f"/api/changesets/{cs}/submit")
            result["state"] = sub.get("state", "UnderReview")
            self.log(f"{cs}: {len(intents)} intents, dry run clean, submitted for signature")
        else:
            self.log(f"{cs}: dry run found {len(result['findings'])} problem(s); the change set stays a draft")
        self.state["pending"] = {"change_set": cs, "files": {m["file"]: {"representation": created_rep.get(m["file"])
                                 or m["state"]["representation"], "hash": m["native_hash"], "item": m["part_number"]}
                                 for m in models}}
        self._save()
        return result

    def pending(self):
        p = self.state.get("pending")
        if not p:
            return None
        cs = self.client.get(f"/api/changesets/{p['change_set']}")
        return {"change_set": p["change_set"], "state": cs.get("state"),
                "approvals": [a["approver"] for a in cs.get("approvals") or [] if a.get("binds")]}

    def commit(self):
        """After the signatures: commit, then the checked-in files are the record's and their leases go back."""
        p = self.state.get("pending")
        if not p:
            raise CheckInError("no open check-in")
        out = self.client.post(f"/api/changesets/{p['change_set']}/commit")
        if out.get("status") != "Committed":
            return out
        for name, f in p["files"].items():
            st = self.state["files"].get(name)
            if st and st["mode"] == "edit":
                try:
                    self.client.unlease(st["representation"])
                except ApiError:
                    pass
            self.state["files"][name] = {"item": f["item"], "representation": f["representation"], "mode": "read",
                                         "record_hash": f["hash"], "lease_expires": None}
        self.state["pending"] = None
        self._save()
        self.log(f"{p['change_set']} committed; leases returned")
        return out
