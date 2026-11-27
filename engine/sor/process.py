# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Work queue for declared reactions (docs/12 §4): a durable to-do list fed by WorkRequested outbox events.

The kernel writes WorkRequested events in the commit transaction; this consumer turns them into work items,
idempotently per (reaction, subject, csn), with its own cursor (independent of the ERP relay). Work items are
coordination data, not engineering truth: whoever answers one (person, service or agent) does so through an
ordinary change set, and completing an item never changes the record by itself.
"""
import json

from .errors import Denied, InvalidRequest, NotFound
from .hashing import canon, h

CURSOR = "workqueue_cursor"
COLUMNS = ("id", "reaction", "version", "subject", "part_number", "team", "task", "facets", "csn", "change_set",
           "state", "claimed_by", "result", "note", "change_id", "kind", "item_key", "due")


class WorkQueue:
    def __init__(self, kernel):
        self.k = kernel

    def pump(self):
        """Create work items for WorkRequested events past the cursor. Returns the number created."""
        k = self.k
        cursor = int(k.meta_get(CURSOR) or 0)
        created = 0
        for oid, payload in k.db.execute("SELECT id, payload FROM outbox WHERE event='WorkRequested' AND id>? "
                                         "ORDER BY id", (cursor,)).fetchall():
            w = json.loads(payload)
            wid = "work:" + h(w["reaction"], w["subject"], w["csn"])[:16]
            cur = k.db.execute(
                "INSERT INTO work_items(id, reaction, version, subject, part_number, team, task, facets, csn, "
                "change_set, state, updated, change_id, kind) VALUES (?,?,?,?,?,?,?,?,?,?,'open',?,?,'reaction') "
                "ON CONFLICT(id) DO NOTHING",
                (wid, w["reaction"], w["version"], w["subject"], w.get("part_number"), w["team"], w["task"],
                 canon(w.get("facets") or []), w["csn"], w["change_set"], k.now(), w.get("change")))
            created += max(cur.rowcount, 0)
            k.meta_set(CURSOR, str(oid))
        return created

    def items(self, team=None, state=None):
        rows = self.k.db.execute(f"SELECT {', '.join(COLUMNS)} FROM work_items ORDER BY csn, id").fetchall()
        out = [dict(zip(COLUMNS, r), facets=json.loads(r[7])) for r in rows]
        return [i for i in out if (team is None or i["team"] == team) and (state is None or i["state"] == state)]

    def get(self, wid):
        found = [i for i in self.items() if i["id"] == wid]
        if not found:
            raise NotFound("not found")
        return found[0]

    def _member(self, principal, team):
        d = self.k.directory()
        if d.kind(principal) == "agent":
            principal = d.attr(principal, "sponsor")     # an agent works for its sponsor's team
        return team in d.groups_of(principal)

    def _transition(self, wid, from_states, **cols):
        """Conditional update: exactly one caller wins a transition (no check-then-set race)."""
        assigns = ", ".join(f"{c}=?" for c in cols)
        marks = ",".join("?" * len(from_states))
        cur = self.k.db.execute(f"UPDATE work_items SET {assigns}, updated=? WHERE id=? AND state IN ({marks})",
                                (*cols.values(), self.k.now(), wid, *from_states))
        if cur.rowcount != 1:
            raise InvalidRequest(f"work item is {self.get(wid)['state']}")

    def claim(self, wid, principal):
        item = self.get(wid)
        if not self._member(principal, item["team"]):
            raise Denied(f"{principal} is not in {item['team']}")
        self._transition(wid, ("open",), state="claimed", claimed_by=principal)

    def complete(self, wid, principal, change_set=None, note=None):
        """Close a work item. A result change set must be committed and touch the subject; closing without
        one is allowed (the work may have been done elsewhere), but never satisfies a gate by itself."""
        item = self.get(wid)
        if not self._member(principal, item["team"]):
            raise Denied(f"{principal} is not in {item['team']}")
        if change_set is not None:
            ops, csn = self.k.committed_ops(change_set), self.k.commit_csn(change_set)
            if ops is None:
                raise InvalidRequest("result change set is not committed")
            if csn <= item["csn"]:
                raise InvalidRequest("result change set must be committed after the work was requested")
            if not any(item["subject"] in (o.get("id"), o.get("definition")) for o in ops):
                raise InvalidRequest("result change set does not touch the work item's subject")
        self._transition(wid, ("open", "claimed"), state="done", result=change_set, note=note)

    def cancel(self, wid, principal, reason):
        item = self.get(wid)
        if not self._member(principal, item["team"]):
            raise Denied(f"{principal} is not in {item['team']}")
        self._transition(wid, ("open", "claimed"), state="cancelled", note=reason)

    def capability_for(self, wid, sponsor, agent, intents, max_objects=5, ttl_s=8 * 3600):
        """Mint a capability for one work item: purpose = the item, scope = its subject (and its facets)."""
        item = self.get(wid)
        if not self._member(sponsor, item["team"]):
            raise Denied(f"{sponsor} is not in {item['team']}")
        scope = {"kind": "entities", "ids": [item["subject"]]}
        if item["facets"]:
            scope["facets"] = item["facets"]
        return self.k.caps.mint(sponsor, sponsor, agent, f"{wid}: {item['task']}", list(intents), [scope],
                                max_objects=max_objects, ttl_s=ttl_s)

    def delegate(self, wid, requester, agent, intents, max_objects=60, ttl_s=8 * 3600):
        """Delegate one work item to an agent (docs/17 §3). The capability's purpose is the item, its scope is the
        item's subject in the view the item is about (a change's implementation item names that view), and it
        names the item so the agent can read its assignment. The requester must be in the item's team, and so must
        the agent's sponsor; minting still checks that both may write there. The item is claimed for the agent.
        Delegating approves nothing: the agent's change set needs the same signatures as anyone's."""
        d = self.k.directory()
        item = self.get(wid)
        view = self.k.view()
        if item["subject"] and view.meta(item["subject"]) and \
                not self.k._visible(d, self.k.read_chain(requester), view, item["subject"]):
            raise NotFound("not found")               # work about an item you may not see does not exist for you
        if d.kind(requester) != "human" or not self._member(requester, item["team"]):
            raise Denied(f"{requester} is not in {item['team']}")
        if d.kind(agent) != "agent":
            raise Denied(f"{agent} is not an agent instance")
        if not self._member(d.attr(agent, "sponsor"), item["team"]):
            raise Denied(f"the sponsor of {agent} is not in {item['team']}")
        if item["state"] not in ("open", "claimed"):
            raise InvalidRequest(f"work item is {item['state']}")
        if item["state"] == "claimed" and item["claimed_by"] != requester and d.kind(item["claimed_by"]) != "agent":
            raise InvalidRequest(f"work item is claimed by {item['claimed_by']}")
        key = (item.get("item_key") or "").split("|")
        if item.get("kind") == "change" and key[0] == "impl" and len(key) == 3:
            scope = {"kind": "view", "root": item["subject"], "view": key[2]}
        else:
            scope = {"kind": "entities", "ids": [item["subject"]]}
            if item["facets"]:
                scope["facets"] = item["facets"]
        token = self.k.caps.mint(requester, d.attr(agent, "sponsor"), agent, f"{wid}: {item['task']}", list(intents),
                                 [scope], max_objects=max_objects, ttl_s=ttl_s, work_item=wid)
        self._transition(wid, (item["state"],), state="claimed", claimed_by=agent)
        return token
