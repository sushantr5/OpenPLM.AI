# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Purpose-bound, attenuable capabilities for agents (04 §4).

A capability narrows authority; it never grants it by itself. Tokens are HMAC-signed records held by the
SoR (a Biscuit-style offline format is future work). Attenuation is checked structurally at mint time and
semantically at commit (every hop's scope must match every target, evaluated over SoR data).
"""
import hashlib
import hmac
import json
import secrets

from .errors import Denied, InvalidRequest
from .hashing import canon
from . import policy as P


class CapabilityService:
    def __init__(self, kernel):
        self.k = kernel

    # ---------------------------------------------------------------- signing
    def _key(self):
        key = self.k.meta_get("cap_key")
        if key is None:
            # Atomic insert-if-absent: concurrent first mints must agree on one key (race found by E2).
            self.k.db.execute("INSERT INTO meta(k, v) VALUES ('cap_key', ?) ON CONFLICT(k) DO NOTHING",
                              (secrets.token_hex(32),))
            key = self.k.meta_get("cap_key")
        return key.encode()

    def _sign(self, payload):
        return hmac.new(self._key(), canon(payload).encode(), hashlib.sha256).hexdigest()

    def _store(self, payload):
        sig = self._sign(payload)
        self.k.db.execute("INSERT INTO capabilities(id, parent, payload, sig) VALUES (?,?,?,?)",
                            (payload["id"], payload["parent"], canon(payload), sig))
        return f"{payload['id']}.{sig}"

    # ---------------------------------------------------------------- representative contexts
    def _selector_ctx(self, sel):
        ctxs = self._base_selector_ctx(sel)
        if sel.get("facets") is not None:
            groups = self.k.view().schema().get("groups") or {}
            missing = [f for f in sel["facets"] if f not in groups]
            if missing:
                raise InvalidRequest(f"facets without an owner: {missing}")
            for c in ctxs:
                c["owned"] = {f: groups[f]["owner"] for f in sel["facets"]}
        return ctxs

    def _base_selector_ctx(self, sel):
        kind = sel.get("kind")
        if kind == "program":
            return [{"program": sel["program"], "view": "engineering"}]
        if kind == "view":
            return [{"view": sel["view"], "program": self.k.head_prop(sel["root"], "program")}]
        if kind == "entities":
            return [{"entity": e, "program": self.k.head_prop(e, "program"), "view": "engineering"} for e in sel["ids"]]
        if kind == "schema":
            return [{"kind": "schema"}]
        raise InvalidRequest(f"unknown selector kind {kind}")

    # ---------------------------------------------------------------- mint
    def mint(self, requester, sponsor, agent, purpose, intents, write_scope, max_objects=1000,
             ttl_s=8 * 3600, delegation_depth=0, work_item=None):
        d = self.k.directory()
        if d.kind(agent) != "agent":
            raise Denied(f"{agent} is not an agent instance")
        if d.attr(agent, "sponsor") != sponsor:
            raise Denied("sponsor must be the agent's sponsor of record")
        cfg = d.agent_config(d.attr(agent, "config"))
        for i in intents:
            if i not in cfg["ceiling"]:
                raise Denied(f"intent {i} exceeds agent configuration ceiling")
        for human in {requester, sponsor}:
            if d.kind(human) != "human":
                raise Denied(f"{human} is not a human principal")
            for sel in write_scope:
                for ctx in self._selector_ctx(sel):
                    ok, why = P.human_can_write(d, human, ctx)
                    if not ok:
                        raise Denied(f"cannot mint: {human} {why}")
        payload = {
            "id": "cap:" + secrets.token_hex(6), "parent": None, "holder": agent,
            "requester": requester, "sponsor": sponsor, "purpose": purpose,
            "intents": sorted(intents), "write_scope": write_scope, "max_objects": max_objects,
            "exp": self.k.now() + ttl_s, "depth": delegation_depth,
            "epoch_floor": self.k.epochs([f"principal:{requester}", f"principal:{sponsor}", f"principal:{agent}"]),
        }
        if work_item:
            payload["work_item"] = work_item          # the assignment this authority exists for (docs/17)
        return self._store(payload)

    # ---------------------------------------------------------------- attenuate
    def _narrower(self, child, parent):
        if parent.get("facets") is not None and not set(child.get("facets") or ["*"]) <= set(parent["facets"]):
            return False
        if child.get("kind") != parent.get("kind") and not (child.get("kind") == "entities" and parent.get("kind") == "view"):
            return False
        kind = child["kind"]
        if kind == "program":
            return child["program"] == parent["program"]
        if kind == "schema":
            return True
        if kind == "view":
            return child["view"] == parent["view"] and (
                child["root"] == parent["root"] or child["root"] in self.k.descendants(parent["root"], parent["view"]))
        if kind == "entities":
            if parent["kind"] == "entities":
                return set(child["ids"]) <= set(parent["ids"])
            desc = self.k.descendants(parent["root"], parent["view"]) | {parent["root"]}
            return set(child["ids"]) <= desc
        return False

    def attenuate(self, parent_token, holder, intents, write_scope, max_objects=None, ttl_s=None):
        chain = self.verify(parent_token)
        parent = chain[-1]
        d = self.k.directory()
        if parent["depth"] <= 0:
            raise Denied("delegation not permitted by parent capability")
        parent_cfg = d.agent_config(d.attr(parent["holder"], "config"))
        if d.attr(holder, "config") not in parent_cfg["allowed_children"]:
            raise Denied("child agent configuration not allowed by parent configuration")
        if d.attr(holder, "sponsor") != parent["sponsor"]:
            raise Denied("child agent must share the parent's sponsor")
        if not set(intents) <= set(parent["intents"]):
            raise Denied("attenuation may not add intents")
        child_ceiling = set(d.agent_config(d.attr(holder, "config"))["ceiling"])
        if not set(intents) <= child_ceiling:
            raise Denied("intents exceed the child agent configuration ceiling")
        for sel in write_scope:
            if not any(self._narrower(sel, ps) for ps in parent["write_scope"]):
                raise Denied("attenuation may not widen scope")
        max_obj = parent["max_objects"] if max_objects is None else max_objects
        if max_obj > parent["max_objects"]:
            raise Denied("attenuation may not raise budgets")
        exp = parent["exp"] if ttl_s is None else min(parent["exp"], self.k.now() + ttl_s)
        payload = {
            "id": "cap:" + secrets.token_hex(6), "parent": parent["id"], "holder": holder,
            "requester": parent["requester"], "sponsor": parent["sponsor"], "purpose": parent["purpose"],
            "intents": sorted(intents), "write_scope": write_scope, "max_objects": max_obj,
            "exp": exp, "depth": parent["depth"] - 1, "epoch_floor": parent["epoch_floor"],
        }
        return self._store(payload)

    # ---------------------------------------------------------------- verify / revoke
    def verify(self, token):
        """Return the hop chain root..leaf; raise Denied on bad signature, revocation or expiry."""
        try:
            cap_id, sig = token.split(".", 1)
        except (AttributeError, ValueError):
            raise Denied("malformed capability token")
        chain = []
        cur, expected_sig = cap_id, sig
        while cur:
            row = self.k.db.execute("SELECT payload, sig FROM capabilities WHERE id=?", (cur,)).fetchone()
            if row is None:
                raise Denied("unknown capability")
            payload_json, stored_sig = row
            payload = json.loads(payload_json)
            if not hmac.compare_digest(self._sign(payload), stored_sig):
                raise Denied("capability signature invalid (tampered)")
            if expected_sig is not None and not hmac.compare_digest(expected_sig, stored_sig):
                raise Denied("capability token signature mismatch")
            if self.k.is_revoked(f"cap:{payload['id']}"):
                raise Denied(f"capability {payload['id']} revoked")
            if payload["exp"] <= self.k.now():
                raise Denied(f"capability {payload['id']} expired")
            chain.append(payload)
            cur, expected_sig = payload["parent"], None
        return list(reversed(chain))

    def revoke(self, cap_id):
        self.k.revoke_key(f"cap:{cap_id}")
