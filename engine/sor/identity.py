# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Identity directory: principals, organizations, groups, roles, relationships, agents and contracts.

Roles are named bundles of relationships (admin vocabulary); they are never assigned to agents.
Agents hold only purpose-bound capabilities (see capability.py).
"""
import copy


class Directory:
    def __init__(self, data=None):
        self.data = copy.deepcopy(data) if data else {
            "principals": {}, "relations": [], "groups": {}, "roles": {},
            "role_assignments": {}, "agent_configs": {}, "contracts": {},
        }

    # ------------------------------------------------------------ principals
    def add_principal(self, pid, kind, org=None, **attrs):
        self.data["principals"][pid] = {"kind": kind, "org": org, "attrs": attrs}

    def principal(self, pid):
        return self.data["principals"].get(pid)

    def kind(self, pid):
        p = self.principal(pid)
        return p["kind"] if p else None

    def org(self, pid):
        p = self.principal(pid)
        return p["org"] if p else None

    def attr(self, pid, name, default=None):
        p = self.principal(pid)
        return p["attrs"].get(name, default) if p else default

    # ------------------------------------------------------------ agents
    def add_agent_config(self, cfg_id, ceiling, harness="sor-hosted", itar_allowed=False,
                         autonomy="A3", allowed_children=()):
        self.data["agent_configs"][cfg_id] = {
            "ceiling": sorted(ceiling), "harness": harness, "itar_allowed": itar_allowed,
            "autonomy": autonomy, "allowed_children": list(allowed_children)}

    def agent_config(self, cfg_id):
        return self.data["agent_configs"].get(cfg_id)

    def add_agent(self, agent_id, config, sponsor, org):
        self.add_principal(agent_id, "agent", org=org, config=config, sponsor=sponsor)

    # ------------------------------------------------------------ relationships, groups, roles
    def add_relation(self, s, r, o):
        rel = [s, r, o]
        if rel not in self.data["relations"]:
            self.data["relations"].append(rel)

    def remove_relation(self, s, r, o):
        self.data["relations"] = [x for x in self.data["relations"] if x != [s, r, o]]

    def define_role(self, role, relations):
        self.data["roles"][role] = [list(x) for x in relations]

    def add_group(self, group, members):
        self.data["groups"][group] = list(members)

    def assign_role(self, subject, role):
        roles = self.data["role_assignments"].setdefault(subject, [])
        if role not in roles:
            roles.append(role)

    def unassign_role(self, subject, role):
        roles = self.data["role_assignments"].get(subject, [])
        if role in roles:
            roles.remove(role)

    def groups_of(self, pid):
        return [g for g, members in self.data["groups"].items() if pid in members]

    def roles_of(self, pid):
        roles = list(self.data["role_assignments"].get(pid, []))
        for g in self.groups_of(pid):
            roles += self.data["role_assignments"].get(g, [])
        return roles

    def has(self, s, r, o):
        if [s, r, o] in self.data["relations"]:
            return True
        for role in self.roles_of(s):
            if [r, o] in self.data["roles"].get(role, []):
                return True
        return False

    # ------------------------------------------------------------ contracts
    def add_contract(self, cid, org, visible_part_numbers):
        self.data["contracts"][cid] = {"org": org, "visible": list(visible_part_numbers)}

    def visible_part_numbers(self, org):
        out = set()
        for c in self.data["contracts"].values():
            if c["org"] == org:
                out.update(c["visible"])
        return out

    def to_json(self):
        return copy.deepcopy(self.data)
