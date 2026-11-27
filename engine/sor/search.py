# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Search at scale (docs/13): a permission-aware search index derived from the record, quick search, property
filters, facets, and saved queries (shared = governed configuration, personal = per user).

The index is a projection: rebuildable from the record and never authoritative. Every query is pre-filtered by
the caller's label classes and reader tokens (the same inputs the read policy uses), and every returned hit is
re-checked against the record, so hidden items are indistinguishable from missing ones. Counts and facets are
computed only over the permission-filtered index; the final check catches index staleness for returned hits.

SQL is compiled from a closed vocabulary (fields, operators, typed parameters) and always parameterized.
"""
import json

from . import policy as P
from . import schema as S
from .errors import InvalidRequest, NotFound
from .hashing import h

COUNT_CAP = 10000
PROMOTED = {"type": "str", "part_number": "str", "name": "str", "program": "str", "status": "str",
            "mass": "number"}                                  # columns in the index; everything else is in props
OPS = {"=", "!=", "<", "<=", ">", ">=", "in", "contains", "prefix", "exists"}
TEXT_OPS, RANGE_OPS = {"contains", "prefix"}, {"<", "<=", ">", ">="}
PARAM_TYPES = {"str": str, "number": (int, float), "int": int, "bool": bool, "list": list}

SQLITE_INDEXES = ["CREATE INDEX IF NOT EXISTS si_pn ON search_index(part_number)",
                  "CREATE INDEX IF NOT EXISTS si_type ON search_index(type, status)"]
PG_INDEXES = [
    ("pn_prefix", "CREATE INDEX IF NOT EXISTS si_pn ON search_index (part_number text_pattern_ops)"),
    ("name_trgm", "CREATE INDEX IF NOT EXISTS si_name_trgm ON search_index USING gin (name public.gin_trgm_ops)"),
    ("type_status_program_mass", "CREATE INDEX IF NOT EXISTS si_type ON search_index (type, status, program, mass_kg)"),
    ("program", "CREATE INDEX IF NOT EXISTS si_program ON search_index (program)"),
    ("mass", "CREATE INDEX IF NOT EXISTS si_mass ON search_index (mass_kg)"),
    ("props_gin", "CREATE INDEX IF NOT EXISTS si_props ON search_index USING gin (props jsonb_path_ops)"),
    ("readers_gin", "CREATE INDEX IF NOT EXISTS si_readers ON search_index USING gin (readers)"),
]


# ------------------------------------------------------------------------------------------- permissions
def reader_context(k, principal):
    """Label classes and reader tokens for a principal's read chain (mirrors policy.read_tier)."""
    d = k.directory()
    chain = k.read_chain(principal)
    humans = [p for p in P.humans_in(d, chain) if d.kind(p) == "human"]
    agents = P.agents_in(d, chain)
    itar_ok = all(d.attr(p, "us_person", False) for p in humans) and \
        all((d.agent_config(d.attr(a, "config")) or {}).get("itar_allowed") for a in agents)
    return {"classes": ["general"] + (["itar"] if itar_ok else []),
            "tokens": sorted({d.org(p) for p in humans}), "principal": principal}


def readers_of(d, part_number):
    out = {P.OWNER_ORG}
    for c in d.data["contracts"].values():
        if part_number in c["visible"]:
            out.add(c["org"])
    return sorted(out)


def label_class(labels):
    return "itar" if "itar" in (labels or []) else "general"


# ------------------------------------------------------------------------------------------- projection
class SearchProjector:
    """Keeps the search index in step with the record: incremental by csn, full rebuild when the directory
    (contracts) changes. Rebuildable at any time; never consulted for authority."""

    def __init__(self, k):
        self.k = k
        if k.db.name == "postgres":
            ensure_pg_indexes(k)

    def _row(self, d, view, eid):
        meta = view.meta(eid)
        if meta is None or meta["type"] not in S.DEFINITION_TYPES:
            return None
        p = view.props(eid, record=False)
        mass = p.get("mass")
        mass_kg = mass.get("value") if isinstance(mass, dict) and mass.get("unit") == "kg" else None
        status = "released" if view.latest_release(eid, "engineering") else "working"
        props = {key: v for key, v in p.items() if key not in ("labels",) and v is not None}
        return (eid, meta["type"], p.get("part_number"), p.get("name"), p.get("program"), status,
                label_class(p.get("labels")), readers_of(d, p.get("part_number")), props, mass_kg, view.csn)

    def _write(self, rows):
        db = self.k.db
        for r in rows:
            db.execute("DELETE FROM search_index WHERE entity_id=?", (r[0],))
            readers, props = (r[7], json.dumps(r[8])) if db.name == "postgres" else (json.dumps(r[7]), json.dumps(r[8]))
            cast = "CAST(? AS jsonb)" if db.name == "postgres" else "?"
            db.execute("INSERT INTO search_index(entity_id, type, part_number, name, program, status, label_class, "
                       f"readers, props, mass_kg, updated_csn) VALUES (?,?,?,?,?,?,?,?,{cast},?,?)",
                       (*r[:7], readers, props, r[9], r[10]))

    def sync(self):
        k = self.k
        d, view = k.directory(), k.view()
        dir_hash = h(d.data["contracts"])
        cursor = int(k.meta_get("search_cursor") or 0)
        if k.meta_get("search_dir_hash") != dir_hash:
            ids = [r[0] for r in k.db.execute("SELECT id FROM entities WHERE created_csn<=?", (view.csn,)).fetchall()]
            k.db.execute("DELETE FROM search_index")
        else:
            ids = set()
            for (ops,) in k.db.execute("SELECT ops FROM commits WHERE csn>? AND csn<=? ORDER BY csn",
                                       (cursor, view.csn)).fetchall():
                for o in json.loads(ops):
                    if o.get("id"):
                        ids.add(o["id"])
                    if o.get("definition"):
                        ids.add(o["definition"])
        rows = [r for r in (self._row(d, view, e) for e in sorted(ids)) if r]
        self._write(rows)
        k.meta_set("search_cursor", str(view.csn))
        k.meta_set("search_dir_hash", dir_hash)
        return {"indexed": len(rows), "as_of_csn": view.csn}


def ensure_pg_indexes(k):
    for _, sql in PG_INDEXES:
        try:
            k.db.execute(sql)
        except k.db.DatabaseError:          # e.g. pg_trgm not installed: search still works, just slower
            pass


# ------------------------------------------------------------------------------------------- SQL compilation
class Q:
    """Accumulates WHERE fragments and parameters for one dialect."""

    def __init__(self, dialect):
        self.pg = dialect == "postgres"
        self.where, self.params = [], []

    def add(self, sql, *params):
        self.where.append(sql)
        self.params.extend(params)

    def permissions(self, ctx):
        marks = ",".join("?" * len(ctx["classes"]))
        self.add(f"label_class IN ({marks})", *ctx["classes"])
        if self.pg:
            self.add("readers @> CAST(? AS text[])", list(ctx["tokens"]))
        else:
            for tok in ctx["tokens"]:
                self.add("readers LIKE ?", f'%"{tok}"%')

    def like(self):
        return "ILIKE" if self.pg else "LIKE"

    def sql(self):
        return " AND ".join(self.where) if self.where else "1=1"


def field_expr(q, prop, kind="str"):
    if prop == "mass":
        return "mass_kg"
    if prop in PROMOTED:
        return prop
    if q.pg:
        return f"(props->>'{prop}')" if kind != "number" else f"CAST(props->>'{prop}' AS double precision)"
    return f"json_extract(props, '$.{prop}')"


def add_condition(q, prop, op, value, kind):
    if not prop.replace("_", "").isalnum():
        raise InvalidRequest(f"bad property name {prop}")
    col = field_expr(q, prop, kind)
    if op == "=" and q.pg and prop not in PROMOTED:
        q.add("props @> CAST(? AS jsonb)", json.dumps({prop: value}))      # GIN-indexed containment
    elif op in ("=", "!=", "<", "<=", ">", ">="):
        q.add(f"{col} {'<>' if op == '!=' else op} ?", value)
    elif op == "in":
        marks = ",".join("?" * len(value))
        q.add(f"{col} IN ({marks})", *value)
    elif op == "contains":
        q.add(f"{col} {q.like()} ?", f"%{value}%")
    elif op == "prefix":
        q.add(f"{col} {q.like()} ?", f"{value}%")
    elif op == "exists":
        q.add(f"{col} IS NOT NULL")
    else:
        raise InvalidRequest(f"unknown operator {op}")


def compile_quick(dialect, ctx, text, limit=50, ranked=False):
    q = Q(dialect)
    q.permissions(ctx)
    terms = [t for t in text.split() if t]
    if not terms:
        raise InvalidRequest("empty search")
    for t in terms:
        # names: case-insensitive substring (trigram index); part numbers: upper-case codes, so a case-sensitive
        # prefix LIKE that the btree pattern index can serve — together PostgreSQL can BitmapOr both indexes
        q.add(f"(name {q.like()} ? OR part_number LIKE ?)", f"%{t}%", f"{t.upper()}%")
    order = "part_number"
    params = list(q.params)
    if ranked and q.pg:
        order = "similarity(name, ?) DESC, part_number"
        params = params + [text]
    # Collect candidates through the indexes first, then order them. Without the materialized step the planner
    # may walk the part-number index in order and filter every row, which is very slow for rare terms. For more
    # than COUNT_CAP matches the page comes from the first COUNT_CAP candidates (the count is flagged as capped).
    page = (f"WITH cand AS MATERIALIZED (SELECT entity_id, part_number, name, type, status FROM search_index "
            f"WHERE {q.sql()} LIMIT {COUNT_CAP + 1}) "
            f"SELECT entity_id, part_number, name, type, status FROM cand ORDER BY {order} LIMIT {int(limit)}")
    count = f"SELECT count(*) FROM (SELECT 1 FROM search_index WHERE {q.sql()} LIMIT {COUNT_CAP + 1}) s"
    return {"page": (page, params), "count": (count, list(q.params)), "where": (q.sql(), list(q.params))}


def compile_facets(dialect, where_sql, params, fields=("type", "status", "material")):
    """Facet counts over at most COUNT_CAP + 1 matching rows: exact when the match count is not capped, an
    approximation over the first candidates otherwise (callers flag it). Exact facets over 100k+ matches cost a
    full read of every matching row in a row store (docs/13 §3)."""
    out = {}
    for f in fields:
        col = field_expr(Q(dialect), f)
        out[f] = (f"SELECT v, count(*) FROM (SELECT {col} AS v FROM search_index WHERE {where_sql} "
                  f"LIMIT {COUNT_CAP + 1}) s GROUP BY v ORDER BY count(*) DESC LIMIT 12", list(params))
    return out


# ------------------------------------------------------------------------------------------- saved queries
def prop_kind(doc, type_name, prop):
    if prop in PROMOTED:
        return PROMOTED[prop]
    types = [type_name] if type_name else list(doc["types"])
    for t in types:
        spec = S.prop_spec(doc, t, prop)
        if spec:
            return "number" if spec.get("type") in ("number", "int", "quantity") else "str"
    return None


def validate_query(doc, qd):
    """Save-time validation: known fields for the type, operator fits the field, every parameter declared."""
    if not qd.get("name") or not isinstance(qd.get("where", []), list):
        raise InvalidRequest("query needs a name and a where list")
    t = qd.get("type")
    if t and t not in doc["types"]:
        raise InvalidRequest(f"query {qd['name']}: unknown type {t}")
    params = qd.get("params") or {}
    for pname, spec in params.items():
        if spec.get("type") not in PARAM_TYPES:
            raise InvalidRequest(f"query {qd['name']}: parameter {pname} needs a type in {sorted(PARAM_TYPES)}")
    for c in qd.get("where", []):
        prop, op = c.get("prop"), c.get("op")
        kind = prop_kind(doc, t, prop or "")
        if kind is None:
            raise InvalidRequest(f"query {qd['name']}: unknown property {prop}")
        if op not in OPS:
            raise InvalidRequest(f"query {qd['name']}: unknown operator {op}")
        if op in TEXT_OPS and kind != "str" or op in RANGE_OPS and kind != "number":
            raise InvalidRequest(f"query {qd['name']}: operator {op} does not fit {prop}")
        if "param" in c and c["param"] not in params:
            raise InvalidRequest(f"query {qd['name']}: parameter {c['param']} is not declared")
    return qd


def bind(qd, values):
    values = dict(values or {})
    out = {}
    for pname, spec in (qd.get("params") or {}).items():
        if pname in values:
            v = values.pop(pname)
        elif "default" in spec:
            v = spec["default"]
        else:
            raise InvalidRequest(f"missing parameter {pname}")
        if not isinstance(v, PARAM_TYPES[spec["type"]]) or (spec["type"] != "bool" and isinstance(v, bool)):
            raise InvalidRequest(f"parameter {pname} must be {spec['type']}")
        out[pname] = v
    if values:
        raise InvalidRequest(f"unknown parameters {sorted(values)}")
    return out


def compile_saved(dialect, doc, ctx, qd, bound, limit=None):
    q = Q(dialect)
    q.permissions(ctx)
    if qd.get("type"):
        q.add("type = ?", qd["type"])
    for c in qd.get("where", []):
        value = bound[c["param"]] if "param" in c else c.get("value")
        add_condition(q, c["prop"], c["op"], value, prop_kind(doc, qd.get("type"), c["prop"]))
    sort = qd.get("sort", "part_number")
    if sort.lstrip("-") not in PROMOTED:
        raise InvalidRequest(f"cannot sort by {sort}")
    col = field_expr(q, sort.lstrip("-"))
    lim = int(limit or qd.get("limit", 50))
    page = (f"SELECT entity_id, part_number, name, type, status FROM search_index WHERE {q.sql()} "
            f"ORDER BY {col} {'DESC' if sort.startswith('-') else 'ASC'}, entity_id LIMIT {lim}")
    count = f"SELECT count(*) FROM (SELECT 1 FROM search_index WHERE {q.sql()} LIMIT {COUNT_CAP + 1}) s"
    return {"page": (page, list(q.params)), "count": (count, list(q.params)), "where": (q.sql(), list(q.params))}


# ------------------------------------------------------------------------------------------- kernel API
def _final_check(k, principal, rows):
    """Complete mediation: every hit is re-checked against the record before it is returned."""
    d, chain, view = k.directory(), k.read_chain(principal), k.view()
    kept = [r for r in rows if view.meta(r[0]) is not None and k._visible(d, chain, view, r[0])]
    return kept, len(rows) - len(kept)


def custom_plans(db):
    """Search predicates depend on their values (a rare term vs a common one, a prefix vs a substring). A cached
    generic plan cannot use the trigram or prefix indexes for an unknown pattern and degrades to a scan, so
    search sessions always plan for the actual values (docs/13 §3.3)."""
    if db.name == "postgres" and not getattr(db, "_search_custom_plans", False):
        db.execute("SET plan_cache_mode = force_custom_plan")
        db._search_custom_plans = True


def _execute(k, principal, compiled, facets=None):
    custom_plans(k.db)
    rows = k.db.execute(*compiled["page"]).fetchall()
    kept, dropped = _final_check(k, principal, rows)
    n = k.db.execute(*compiled["count"]).fetchone()[0]
    out = {"rows": [{"id": r[0], "part_number": r[1], "name": r[2], "type": r[3], "status": r[4]} for r in kept],
           "count": min(n, COUNT_CAP), "count_capped": n > COUNT_CAP, "dropped_by_final_check": dropped,
           "as_of_csn": int(k.meta_get("search_cursor") or 0), "head_csn": k.head()}
    out["stale"] = out["head_csn"] > out["as_of_csn"]
    if facets:
        out["facets"] = {f: [list(r) for r in k.db.execute(*sql).fetchall()]
                         for f, sql in compile_facets(k.db.name, *compiled["where"], fields=facets).items()}
        out["facets_exact"] = not out["count_capped"]
    return out


def quick_search(k, principal, text, limit=50, ranked=False, facets=None):
    compiled = compile_quick(k.db.name, reader_context(k, principal), text, limit, ranked)
    return dict(_execute(k, principal, compiled, facets), text=text)


def shared_queries(k):
    return k.view().schema().get("queries", {})


def save_personal(k, principal, definition):
    """Personal queries are the user's own convenience: validated, versioned, private, not governed."""
    if k.directory().kind(principal) is None:
        raise InvalidRequest(f"unknown principal {principal}")
    validate_query(k.view().schema(), definition)
    row = k.db.execute("SELECT version FROM saved_queries WHERE owner=? AND name=?",
                       (principal, definition["name"])).fetchone()
    version = (row[0] + 1) if row else 1
    k.db.execute("DELETE FROM saved_queries WHERE owner=? AND name=?", (principal, definition["name"]))
    k.db.execute("INSERT INTO saved_queries(owner, name, version, definition, created) VALUES (?,?,?,?,?)",
                 (principal, definition["name"], version, json.dumps(definition, sort_keys=True), k.now()))
    return {"owner": principal, "name": definition["name"], "version": version}


def list_queries(k, principal):
    shared = [{"name": n, "source": "shared", "version": q.get("version", 1), "params": q.get("params", {})}
              for n, q in sorted(shared_queries(k).items())]
    personal = [{"name": r[0], "source": "personal", "version": r[1], "params": json.loads(r[2]).get("params", {})}
                for r in k.db.execute("SELECT name, version, definition FROM saved_queries WHERE owner=? ORDER BY name",
                                      (principal,)).fetchall()]
    return personal + shared


def run_query(k, principal, name, params=None, facets=None, limit=None):
    """Run a saved query with the caller's permissions: the caller's personal query of that name first, then the
    shared one. Results carry the index csn and a result hash (same query + params + index state → same hash)."""
    row = k.db.execute("SELECT definition, version FROM saved_queries WHERE owner=? AND name=?",
                       (principal, name)).fetchone()
    if row:
        qd, version, source = json.loads(row[0]), row[1], "personal"
    elif name in shared_queries(k):
        qd = shared_queries(k)[name]
        version, source = qd.get("version", 1), "shared"
    else:
        raise NotFound("not found")
    bound = bind(qd, params)
    doc = k.view().schema()
    compiled = compile_saved(k.db.name, doc, reader_context(k, principal), qd, bound, limit)
    out = _execute(k, principal, compiled, facets)
    out.update({"query": name, "version": version, "source": source, "params": bound})
    out["result_hash"] = h(name, version, bound, [r["id"] for r in out["rows"]], out["count"], out["as_of_csn"])
    return out
