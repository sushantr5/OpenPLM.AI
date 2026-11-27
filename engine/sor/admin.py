# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Governed directory administration for a user-management dashboard (docs/16 §5).

The kernel's `update_directory` is an unguarded bootstrap API. This module is the governed path a UI uses:
- only platform admins administer, and every change is a request with a closed vocabulary of operations;
- requests that add access (people, role grants, group membership, attribute changes that widen access, role
  definitions, agents, supplier contracts) need a second admin's decision; requests that only remove access apply
  at once, because a late removal is the larger risk;
- accounts are disabled, never deleted, and ids are never reused, so every past signature stays attributable;
- disabling revokes the principal's key, so the next decision (including commits of change sets drafted earlier)
  refuses it; removing a role advances the principal's revocation epoch;
- every applied operation is written to an append-only, hash-chained log, with the directory snapshot hash before
  and after; `verify` checks that chain next to the commit history;
- `attest` records a periodic access review of one principal; the overview lists who is due;
- a role grant may carry `until` (time-bound access, as with privileged-identity management); `expire` removes
  grants whose time has passed and logs it. Between expiry and the sweep the grant still applies: the sweep runs with
  the other coordination services, so the lag is their interval [R];
- the last active platform admin cannot be removed or disabled.
"""
import json
import re
import secrets

from .errors import Denied, InvalidRequest, NotFound
from .hashing import canon, h
from .identity import Directory

LOCK_KEY = 0x444952          # "DIR": serializes directory changes and log appends
REVIEW_DAYS = 90
DORMANT_DAYS = 90
DAY = 86400.0
PRIVILEGED = ("admin", "design_authority", "manufacturing_authority", "change_board", "configuration_management",
              "quality", "change_driver")
# Pairs a reviewer should look at when one person holds both in the same scope (flagged, not blocked: the kernel
# already keeps every approver outside the actor chain of the change set they sign).
SOD_PAIRS = (("planner", "manufacturing_authority"), ("admin", "design_authority"),
             ("configuration_management", "change_board"))
OPS = ("add_person", "set_attribute", "assign_role", "unassign_role", "create_group", "add_member", "remove_member",
       "define_role", "add_agent", "disable", "set_contract", "attest", "define_agent_config", "set_agent_config")
CONFIG_ID = re.compile(r"^agentcfg:[a-z0-9][a-z0-9-]*@[0-9]+(\.[0-9]+)*$")
HARNESSES = ("sor-hosted", "external")
REMOVALS = ("unassign_role", "remove_member", "disable", "attest")
WIDENING_ATTRS = ("us_person",)


# ------------------------------------------------------------------------------------------- reads
def _admin(k, principal):
    d = k.directory()
    if not d.has(principal, "admin", "platform") or k.is_revoked(f"principal:{principal}"):
        raise Denied("user administration requires admin(platform)")
    return d


def _relations(d, p):
    rels = {tuple(r) for role in d.roles_of(p) for r in d.data["roles"].get(role, [])}
    rels |= {(r, o) for s, r, o in d.data["relations"] if s == p}
    return sorted(rels)


def _last_activity(k):
    """Last commit (as actor) or signature per principal, from receipts and approvals."""
    last = {}
    for payload, at in k.db.execute("SELECT r.payload, c.at FROM receipts r JOIN commits c ON c.change_set = "
                                    "r.change_set").fetchall():
        for p in json.loads(payload).get("chain") or []:
            last[p] = max(last.get(p, 0), at)
    for approver, at in k.db.execute("SELECT approver, at FROM approvals").fetchall():
        last[approver] = max(last.get(approver, 0), at)
    return last


def _attested(k):
    out = {}
    for target, at in k.db.execute("SELECT target, at FROM directory_log WHERE op='attest'").fetchall():
        out[target] = max(out.get(target, 0), at)
    return out


def directory_view(k, principal):
    """People, agents, services, groups, roles and contracts with their effective access and status."""
    d = _admin(k, principal)
    last, attested, now = _last_activity(k), _attested(k), k.now()
    people, agents, services = [], [], []
    expiry = d.data.get("grant_expiry") or {}
    for p, v in sorted(d.data["principals"].items()):
        row = {"principal": p, "kind": v["kind"], "org": v["org"], "attrs": v["attrs"],
               "expiring_roles": {r: expiry[_grant_key(p, r)] for r in d.data["role_assignments"].get(p, [])
                                  if _grant_key(p, r) in expiry},
               "disabled": k.is_revoked(f"principal:{p}"), "roles": sorted(set(d.data["role_assignments"].get(p, []))),
               "via_groups": {g: sorted(d.data["role_assignments"].get(g, [])) for g in d.groups_of(p)},
               "relations": [list(r) for r in _relations(d, p)], "last_activity": last.get(p),
               "last_review": attested.get(p)}
        row["privileged"] = [list(r) for r in _relations(d, p) if r[0] in PRIVILEGED]
        row["review_due"] = not row["disabled"] and (attested.get(p) or 0) < now - REVIEW_DAYS * DAY
        if v["kind"] == "agent":
            cfg = d.agent_config(v["attrs"].get("config")) or {}
            sponsor = v["attrs"].get("sponsor")
            row.update(config=v["attrs"].get("config"), ceiling=cfg.get("ceiling"), harness=cfg.get("harness"),
                       itar_allowed=cfg.get("itar_allowed"), sponsor=sponsor,
                       sponsor_disabled=bool(sponsor) and k.is_revoked(f"principal:{sponsor}"))
            agents.append(row)
        elif v["kind"] == "service":
            services.append(row)
        else:
            people.append(row)
    groups = [{"group": g, "members": sorted(m), "roles": sorted(d.data["role_assignments"].get(g, []))}
              for g, m in sorted(d.data["groups"].items())]
    roles = [{"role": r, "relations": rels,
              "holders": sorted(p for p in d.data["principals"] if r in d.roles_of(p)),
              "privileged": any(rel[0] in PRIVILEGED for rel in rels)} for r, rels in sorted(d.data["roles"].items())]
    contracts = [{"contract": c, **v} for c, v in sorted(d.data["contracts"].items())]
    configs = [{"config": c, **v} for c, v in sorted(d.data["agent_configs"].items())]
    return {"people": people, "agents": agents, "services": services, "groups": groups, "roles": roles,
            "contracts": contracts, "agent_configs": configs, "intents": _agent_intents(), "now": now}


def sod_conflicts(d):
    out = []
    for p, v in sorted(d.data["principals"].items()):
        rels = _relations(d, p)
        for a, b in SOD_PAIRS:
            for ra, oa in rels:
                if ra != a:
                    continue
                for rb, ob in rels:
                    if rb == b and (oa == ob or a == "admin"):
                        out.append({"principal": p, "holds": [[ra, oa], [rb, ob]]})
    return out


def itar_exposure(k, d, active):
    """Potential exposure (non-US people while ITAR-labelled items exist; the labels hide those items from them)
    kept apart from actual exposure (ITAR-labelled disclosures recorded to non-US recipients), as DDTC separates
    potential access from release."""
    items = k.db.execute("SELECT COUNT(DISTINCT entity_id) FROM assertions WHERE prop='labels' AND to_csn IS NULL "
                         "AND value LIKE ?", ('%"itar"%',)).fetchone()[0]
    actual = []
    for recipient, labels, at in k.db.execute("SELECT recipient, labels, at FROM disclosures").fetchall():
        if "itar" in json.loads(labels or "[]") and not d.attr(recipient, "us_person", False):
            actual.append({"recipient": recipient, "at": at})
    return {"labelled_items": items,
            "non_us_people": [p["principal"] for p in active if not p["attrs"].get("us_person")],
            "actual_disclosures_to_non_us": actual}


def overview(k, principal):
    """What an administrator needs at a glance (docs/16 §5): people and status, privileged holders, agents and
    their sponsors, dormant accounts, reviews due, conflicts, pending requests and recent changes."""
    view = directory_view(k, principal)
    d = k.directory()
    now = view["now"]
    people = view["people"]
    active = [p for p in people if not p["disabled"]]
    caps = k.db.execute("SELECT id, payload FROM capabilities").fetchall()
    live = [json.loads(c[1]) for c in caps if not k.is_revoked(f"cap:{c[0]}") and json.loads(c[1])["exp"] > now]
    return {
        "counts": {"people": len(people), "active": len(active), "disabled": len(people) - len(active),
                   "external": sum(1 for p in active if p["org"] != "org:acme"),
                   "non_us": sum(1 for p in active if not p["attrs"].get("us_person")),
                   "agents": len(view["agents"]), "services": len(view["services"]),
                   "groups": len(view["groups"]), "roles": len(view["roles"]), "live_capabilities": len(live)},
        "by_org": {org: sum(1 for p in active if p["org"] == org) for org in sorted({p["org"] for p in active})},
        "privileged": [{"principal": p["principal"], "relations": p["privileged"]} for p in active if p["privileged"]],
        "dormant": [p["principal"] for p in active if (p["last_activity"] or 0) < now - DORMANT_DAYS * DAY],
        "review_due": [p["principal"] for p in active if p["review_due"]],
        "orphaned_agents": [a["principal"] for a in view["agents"] if a["sponsor_disabled"] and not a["disabled"]],
        "expiring_capabilities": sorted(({"id": c["id"], "holder": c["holder"], "exp": c["exp"]} for c in live
                                         if c["exp"] < now + 7 * DAY), key=lambda c: c["exp"]),
        "sod_conflicts": sod_conflicts(d),
        "time_bound": sorted(({"subject": _grant_parts(key)[0], "role": _grant_parts(key)[1], "until": until}
                              for key, until in (d.data.get("grant_expiry") or {}).items()), key=lambda g: g["until"]),
        "itar": itar_exposure(k, d, active),
        "pending": [r for r in requests(k, principal) if r["state"] == "pending"],
        "recent": log(k, principal, 10),
        "now": now}


def requests(k, principal):
    _admin(k, principal)
    cols = ("id", "at", "requester", "ops", "reason", "state", "needs_second", "decided_by", "decided_at", "note")
    rows = k.db.execute(f"SELECT {', '.join(cols)} FROM directory_requests ORDER BY at DESC, id").fetchall()
    return [dict(zip(cols, r), ops=json.loads(r[3]), needs_second=bool(r[6])) for r in rows]


def log(k, principal, limit=100):
    _admin(k, principal)
    cols = ("seq", "at", "actor", "approver", "request", "op", "target", "detail", "before_hash", "after_hash")
    rows = k.db.execute(f"SELECT {', '.join(cols)} FROM directory_log ORDER BY seq DESC LIMIT ?", (int(limit),)).fetchall()
    return [dict(zip(cols, r), detail=json.loads(r[7])) for r in rows]


# ------------------------------------------------------------------------------------------- writes
def _check(d, ops, k):
    """Validate a request against the current directory; returns whether a second admin must decide it."""
    if not isinstance(ops, list) or not ops:
        raise InvalidRequest("a request is a non-empty list of operations")
    widening, disabled = False, set()
    d = Directory(d.to_json())                 # each operation is checked against the state the earlier ones leave
    for op in ops:
        kind = op.get("op") if isinstance(op, dict) else None
        if kind not in OPS:
            raise InvalidRequest(f"unknown operation {kind}; allowed: {list(OPS)}")
        p = op.get("principal")
        if kind in ("add_person", "add_agent"):
            if not isinstance(p, str) or ":" not in p:
                raise InvalidRequest("a principal id looks like human:name or agent:name#n")
            if p in d.data["principals"] or k.db.execute("SELECT 1 FROM directory_log WHERE target=? LIMIT 1",
                                                          (p,)).fetchone():
                raise InvalidRequest(f"{p} exists or existed: ids are never reused")
            if kind == "add_person" and not p.startswith("human:"):
                raise InvalidRequest("people have human: ids")
            if kind == "add_agent":
                if not p.startswith("agent:") or d.agent_config(op.get("config")) is None:
                    raise InvalidRequest("an agent needs an agent: id and a known configuration")
                if d.kind(op.get("sponsor")) != "human":
                    raise InvalidRequest("an agent needs a human sponsor")
        elif kind in ("set_attribute", "disable", "attest"):
            if d.principal(p) is None:
                raise InvalidRequest(f"unknown principal {p}")
            if kind == "set_attribute" and op.get("attr") not in ("us_person", "display_name"):
                raise InvalidRequest("attributes are us_person and display_name")
        elif kind in ("assign_role", "unassign_role"):
            subj = op.get("subject")
            if op.get("until") is not None and (not isinstance(op["until"], (int, float)) or op["until"] <= k.now()):
                raise InvalidRequest("until is a future time (epoch seconds)")
            if d.principal(subj) is None and subj not in d.data["groups"]:
                raise InvalidRequest(f"unknown person or group {subj}")
            if op.get("role") not in d.data["roles"]:
                raise InvalidRequest(f"unknown role {op.get('role')}")
            if d.kind(subj) == "agent":
                raise InvalidRequest("roles are never assigned to agents; they act through capabilities")
            held = op["role"] in d.data["role_assignments"].get(subj, [])
            same_expiry = (d.data.get("grant_expiry") or {}).get(_grant_key(subj, op["role"])) == op.get("until")
            if (kind == "assign_role" and held and same_expiry) or (kind == "unassign_role" and not held):
                raise InvalidRequest(f"{subj} {'already holds' if held else 'does not hold'} {op['role']}: "
                                     f"nothing would change")
        elif kind in ("add_member", "remove_member"):
            if op.get("group") not in d.data["groups"] or d.principal(p) is None:
                raise InvalidRequest("add_member needs a known group and principal")
            if d.kind(p) == "agent":
                raise InvalidRequest("agents are not group members")
            member = p in d.data["groups"][op["group"]]
            if (kind == "add_member") == member:
                raise InvalidRequest(f"{p} is {'already' if member else 'not'} in {op['group']}: nothing would change")
        elif kind == "create_group":
            if not isinstance(op.get("group"), str) or op["group"] in d.data["groups"]:
                raise InvalidRequest("a new group needs a new name")
        elif kind == "define_role":
            rels = op.get("relations")
            if not isinstance(op.get("role"), str) or not isinstance(rels, list) or \
                    not all(isinstance(r, list) and len(r) == 2 for r in rels):
                raise InvalidRequest("a role is a name and a list of [relation, object]")
        elif kind == "define_agent_config":
            # An agent configuration is the ceiling of what its agents may ever draft. Versions are immutable: a new
            # ceiling is a new version, so every past capability and receipt still names exactly what applied.
            from .intents import CATALOG
            cfg = op.get("config")
            if not isinstance(cfg, str) or not CONFIG_ID.match(cfg):
                raise InvalidRequest("a configuration id looks like agentcfg:name@1.0")
            if d.agent_config(cfg) is not None or k.db.execute("SELECT 1 FROM directory_log WHERE target=? LIMIT 1",
                                                                (cfg,)).fetchone():
                raise InvalidRequest(f"{cfg} exists: configurations are immutable, define a new version")
            ceiling = op.get("ceiling")
            if not isinstance(ceiling, list) or not ceiling or not all(isinstance(i, str) for i in ceiling):
                raise InvalidRequest("a configuration names at least one intent its agents may draft")
            unknown = sorted(set(ceiling) - set(CATALOG))
            if unknown:
                raise InvalidRequest(f"unknown intents {unknown}")
            if set(ceiling) & {"schema_change"}:
                raise InvalidRequest("agents never change the schema; a person drafts schema changes")
            if op.get("harness", "sor-hosted") not in HARNESSES:
                raise InvalidRequest(f"harness is one of {list(HARNESSES)}")
            children = op.get("allowed_children") or []
            if not isinstance(children, list) or any(d.agent_config(c) is None for c in children):
                raise InvalidRequest("allowed_children names existing configurations")
        elif kind == "set_agent_config":
            if d.kind(p) != "agent":
                raise InvalidRequest(f"{p} is not an agent")
            if d.agent_config(op.get("config")) is None:
                raise InvalidRequest(f"unknown configuration {op.get('config')}")
            if d.attr(p, "config") == op["config"]:
                raise InvalidRequest(f"{p} already uses {op['config']}: nothing would change")
        elif kind == "set_contract":
            if not isinstance(op.get("contract"), str) or not isinstance(op.get("parts"), list) or not op.get("org"):
                raise InvalidRequest("a contract has an id, an org and a list of visible part numbers")
        removal = kind in REMOVALS or (kind == "set_attribute" and
                                       (op.get("attr") not in WIDENING_ATTRS or not op.get("value")))
        widening = widening or not removal
        _apply(d, op, set(), disabled)
    if not [p for p in d.data["principals"] if d.has(p, "admin", "platform") and p not in disabled
            and not k.is_revoked(f"principal:{p}")]:
        raise InvalidRequest("the last active platform admin cannot be removed")
    return widening


def _apply(d, op, revoke, disable):
    kind = op["op"]
    p = op.get("principal")
    if kind == "add_person":
        d.add_principal(p, "human", org=op.get("org") or "org:acme", us_person=bool(op.get("us_person")),
                        display_name=op.get("display_name"))
    elif kind == "add_agent":
        d.add_agent(p, op["config"], op["sponsor"], d.org(op["sponsor"]))
    elif kind == "set_attribute":
        d.data["principals"][p]["attrs"][op["attr"]] = op.get("value")
        revoke.add(f"principal:{p}")
    elif kind == "assign_role":
        d.assign_role(op["subject"], op["role"])
        expiry = d.data.setdefault("grant_expiry", {})
        if op.get("until") is not None:
            expiry[_grant_key(op["subject"], op["role"])] = op["until"]
        else:
            expiry.pop(_grant_key(op["subject"], op["role"]), None)
    elif kind == "unassign_role":
        d.unassign_role(op["subject"], op["role"])
        d.data.setdefault("grant_expiry", {}).pop(_grant_key(op["subject"], op["role"]), None)
        revoke |= {f"principal:{m}" for m in d.data["groups"].get(op["subject"], [op["subject"]])}
    elif kind == "create_group":
        d.add_group(op["group"], [])
    elif kind == "add_member":
        if p not in d.data["groups"][op["group"]]:
            d.data["groups"][op["group"]].append(p)
    elif kind == "remove_member":
        d.data["groups"][op["group"]] = [m for m in d.data["groups"][op["group"]] if m != p]
        revoke.add(f"principal:{p}")
    elif kind == "define_role":
        d.define_role(op["role"], op["relations"])
        revoke |= {f"principal:{m}" for m in d.data["principals"] if op["role"] in d.roles_of(m)}
    elif kind == "set_contract":
        d.add_contract(op["contract"], op["org"], op["parts"])
    elif kind == "define_agent_config":
        d.add_agent_config(op["config"], op["ceiling"], harness=op.get("harness", "sor-hosted"),
                           itar_allowed=bool(op.get("itar_allowed")),
                           autonomy="A3" if op.get("harness", "sor-hosted") == "sor-hosted" else "A2",
                           allowed_children=op.get("allowed_children") or ())
    elif kind == "set_agent_config":
        d.data["principals"][p]["attrs"]["config"] = op["config"]
        revoke.add(f"principal:{p}")            # capabilities minted under the old ceiling stop working
    elif kind == "disable":
        disable.add(p)


def _agent_intents():
    """Intents a configuration may grant (never schema changes), for the admin's configuration form."""
    from .intents import CATALOG
    return sorted(i for i in CATALOG if i != "schema_change")


def _grant_key(subject, role):
    return canon([subject, role])


def _grant_parts(key):
    return json.loads(key)


def _target(op):
    if op.get("op") == "define_agent_config":
        return op.get("config")
    return op.get("principal") or op.get("subject") or op.get("group") or op.get("role") or op.get("contract")


def _commit(k, request_id, requester, approver, ops):
    """Apply ops and append their log entries in one transaction."""
    for attempt in range(k.MAX_COMMIT_ATTEMPTS):
        k.db.begin_write(k)
        try:
            k.db.lock_xact(LOCK_KEY)
            d = k.directory()
            before = h(d.to_json())
            entries = []
            for op in ops:
                revoke, disable = set(), set()
                snap = h(d.to_json())
                _apply(d, op, revoke, disable)
                entries.append((op, snap, h(d.to_json()), revoke, disable))
            k.db.execute("UPDATE directory SET doc=? WHERE id=1", (canon(d.to_json()),))
            at = k.now()
            prev = k.db.fresh("SELECT hash FROM directory_log ORDER BY seq DESC LIMIT 1").fetchone()
            prev_hash = prev[0] if prev else h("directory-log-genesis")
            for op, snap, after, revoke, disable in entries:
                for key in sorted(revoke):
                    k._bump(key, revoked=False)
                for p in sorted(disable):
                    k.revoke_key(f"principal:{p}")
                detail = canon({key: v for key, v in op.items() if key != "op"})
                row_hash = h(prev_hash, at, requester, approver, request_id, op["op"], _target(op), detail, snap, after)
                k.db.execute("INSERT INTO directory_log(at, actor, approver, request, op, target, detail, before_hash, "
                             "after_hash, prev_hash, hash) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                             (at, requester, approver, request_id, op["op"], _target(op), detail, snap, after,
                              prev_hash, row_hash))
                prev_hash = row_hash
            k.db.commit()
            return before
        except k.db.Retryable:
            k.db.rollback()
        except Exception:
            k.db.rollback()
            raise
    raise InvalidRequest("directory busy; retry")


def expire(k):
    """Remove role grants whose `until` has passed, one at a time, so a grant that cannot be removed (it would leave
    no active admin) never holds the others back; each removal is logged with the system as actor."""
    expiry = k.directory().data.get("grant_expiry") or {}
    removed = []
    for key in sorted(key for key, until in expiry.items() if until <= k.now()):
        subject, role = _grant_parts(key)
        ops = [{"op": "unassign_role", "subject": subject, "role": role, "expired": True}]
        try:
            _check(k.directory(), ops, k)
        except InvalidRequest:              # e.g. the last active admin: keep this grant for now
            continue
        rid = "dr:" + secrets.token_hex(6)
        k.db.execute("INSERT INTO directory_requests(id, at, requester, ops, reason, state, needs_second, decided_at) "
                     "VALUES (?,?,?,?,?,?,?,?)", (rid, k.now(), "svc:directory", canon(ops), "time-bound grant expired",
                                                  "applied", 0, k.now()))
        _commit(k, rid, "svc:directory", None, ops)
        removed.append([subject, role])
    return removed


def _widens(d, ops, principal):
    """Whether applying `ops` would change the principal's own relations or attributes, by any path."""
    after = Directory(d.to_json())
    for op in ops:
        _apply(after, op, set(), set())
    return (_relations(after, principal) != _relations(d, principal)
            or (after.principal(principal) or {}).get("attrs") != (d.principal(principal) or {}).get("attrs")
            or any(op.get("principal") == principal or op.get("subject") == principal for op in ops))


def propose(k, principal, ops, reason=""):
    """Request a directory change. Removals and attestations apply at once; anything that adds access waits for a
    second admin. The requester can never decide their own request."""
    d = _admin(k, principal)
    widening = _check(d, ops, k)
    if any(op.get("op") == "disable" and op.get("principal") == principal for op in ops):
        raise InvalidRequest("an admin does not disable themselves")
    if any(op.get("op") == "attest" and op.get("principal") == principal for op in ops):
        raise InvalidRequest("an admin does not review their own access")
    rid = "dr:" + secrets.token_hex(6)
    k.db.execute("INSERT INTO directory_requests(id, at, requester, ops, reason, state, needs_second) VALUES "
                 "(?,?,?,?,?,?,?)", (rid, k.now(), principal, canon(ops), reason or "", "pending", 1 if widening else 0))
    if widening:
        return {"request": rid, "state": "pending", "needs_second": True}
    _commit(k, rid, principal, None, ops)
    k.db.execute("UPDATE directory_requests SET state='applied', decided_at=? WHERE id=?", (k.now(), rid))
    return {"request": rid, "state": "applied", "needs_second": False}


def decide(k, principal, request_id, decision, note=""):
    d = _admin(k, principal)
    row = k.db.execute("SELECT requester, ops, state FROM directory_requests WHERE id=?", (request_id,)).fetchone()
    if row is None:
        raise NotFound("not found")
    requester, ops, state = row[0], json.loads(row[1]), row[2]
    if state != "pending":
        raise InvalidRequest(f"request is {state}")
    if decision not in ("approve", "reject", "cancel"):
        raise InvalidRequest("decision is approve, reject or cancel")
    if decision == "cancel":
        if principal != requester:
            raise Denied("only the requester cancels a request")
    elif principal == requester:
        raise Denied("separation of duties: a second admin decides")
    if decision == "approve":
        if _widens(d, ops, principal):
            raise Denied("an admin does not approve a change to their own access, directly or through a group or role")
        _check(d, ops, k)                                  # still valid against today's directory
        _commit(k, request_id, requester, principal, ops)
    state = {"approve": "applied", "reject": "rejected", "cancel": "cancelled"}[decision]
    cur = k.db.execute("UPDATE directory_requests SET state=?, decided_by=?, decided_at=?, note=? WHERE id=? AND "
                       "state='pending'", (state, principal, k.now(), note or "", request_id))
    if cur.rowcount != 1:
        raise InvalidRequest("request was decided concurrently")
    return {"request": request_id, "state": state}


def verify_log(k):
    """The log's hash chain, each entry starting from the directory the previous one left, and the stored directory
    equal to the last entry's result: a directory change made around the log shows."""
    prev, last_after = h("directory-log-genesis"), None
    for seq, at, actor, approver, request, op, target, detail, before, after, prev_hash, row_hash in k.db.execute(
            "SELECT seq, at, actor, approver, request, op, target, detail, before_hash, after_hash, prev_hash, hash "
            "FROM directory_log ORDER BY seq").fetchall():
        if prev_hash != prev or h(prev_hash, at, actor, approver, request, op, target, detail, before, after) != row_hash:
            return False
        if last_after is not None and before != last_after:
            return False
        prev, last_after = row_hash, after
    return last_after is None or h(k.directory().to_json()) == last_after


def verify(k, principal):
    _admin(k, principal)
    out = k.verify_history()
    out["directory_log_ok"] = verify_log(k)
    out["ok"] = out["ok"] and out["directory_log_ok"]
    return out
