# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Storage backends for the kernel: SQLite (default, stdlib) and PostgreSQL (optional, psycopg 3).

The kernel issues portable SQL with `?` placeholders and standard UPSERT syntax (`ON CONFLICT … DO …`,
supported by SQLite >= 3.24 and PostgreSQL). A backend supplies DDL, transactions, commit sequencing
and error classes.

Commit sequencing (csn assignment + hash chain) is the only globally serial step (05 §6):
- sqlite         one writer at a time (BEGIN IMMEDIATE): the whole commit is serial.
- pg-serial      a session advisory lock per domain is taken *before* BEGIN SERIALIZABLE, so the
                 snapshot is fresh and the whole commit is serial (ordered admission, one executor).
- pg-parallel    commits execute concurrently under SERIALIZABLE (SSI). Only sequencing and the
                 writes run under a transaction-level advisory lock; the latest committed head and
                 hash are read on a side connection. SSI is the safety net for anything the
                 scheduler did not declare (ADR-038).
"""
import sqlite3
import time

COMMIT_LOCK_KEY = 0x50_4C_4D  # "PLM": advisory-lock key for the (single) prototype domain
WORK_ITEM_COLUMNS = (("change_id", "TEXT"), ("kind", "TEXT"), ("item_key", "TEXT"), ("due", "REAL"))   # docs/15

SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS entities(id TEXT PRIMARY KEY, domain TEXT, type TEXT, created_csn INTEGER, schema_ver INTEGER);
CREATE TABLE IF NOT EXISTS assertions(entity_id TEXT, prop TEXT, value TEXT, cited TEXT, integrity TEXT,
  schema_ver INTEGER, change_set TEXT, from_csn INTEGER, to_csn INTEGER, PRIMARY KEY(entity_id, prop, from_csn));
CREATE INDEX IF NOT EXISTS ix_assert_val ON assertions(prop, value);
CREATE TABLE IF NOT EXISTS part_numbers(domain TEXT, pn TEXT, entity_id TEXT, csn INTEGER, PRIMARY KEY(domain, pn));
CREATE TABLE IF NOT EXISTS change_sets(id TEXT PRIMARY KEY, data TEXT, state TEXT);
CREATE TABLE IF NOT EXISTS approvals(change_set TEXT, approver TEXT, meaning TEXT, bound TEXT, at REAL);
CREATE INDEX IF NOT EXISTS ix_approvals_cs ON approvals(change_set);
CREATE TABLE IF NOT EXISTS commits(csn INTEGER PRIMARY KEY, change_set TEXT, ops TEXT, ops_hash TEXT,
  receipts_hash TEXT, prev_hash TEXT, hash TEXT, at REAL);
CREATE INDEX IF NOT EXISTS ix_commits_cs ON commits(change_set);
CREATE TABLE IF NOT EXISTS releases(tag TEXT PRIMARY KEY, definition TEXT, view TEXT, label TEXT, csn INTEGER,
  manifest TEXT, merkle_root TEXT);
CREATE INDEX IF NOT EXISTS ix_releases_def ON releases(definition, view, csn);
CREATE TABLE IF NOT EXISTS schema_versions(version INTEGER PRIMARY KEY, doc TEXT, csn INTEGER);
CREATE TABLE IF NOT EXISTS directory(id INTEGER PRIMARY KEY CHECK(id=1), doc TEXT);
CREATE TABLE IF NOT EXISTS revocations(key TEXT PRIMARY KEY, epoch INTEGER, revoked INTEGER);
CREATE TABLE IF NOT EXISTS capabilities(id TEXT PRIMARY KEY, parent TEXT, payload TEXT, sig TEXT);
CREATE TABLE IF NOT EXISTS cap_usage(root TEXT, entity_id TEXT, PRIMARY KEY(root, entity_id));
CREATE TABLE IF NOT EXISTS receipts(id TEXT PRIMARY KEY, change_set TEXT, payload TEXT);
CREATE TABLE IF NOT EXISTS outbox(id INTEGER PRIMARY KEY AUTOINCREMENT, csn INTEGER, event TEXT, payload TEXT,
  delivered INTEGER DEFAULT 0, attempts INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS tlog(seq INTEGER PRIMARY KEY AUTOINCREMENT, csn INTEGER UNIQUE, commit_hash TEXT, head TEXT);
CREATE TABLE IF NOT EXISTS idempotency(key TEXT PRIMARY KEY, request_hash TEXT, outcome TEXT);
CREATE TABLE IF NOT EXISTS external_confirmations(change_set TEXT, system TEXT, data TEXT);
CREATE TABLE IF NOT EXISTS blobs(hash TEXT PRIMARY KEY, size INTEGER, media_type TEXT, data BLOB);
CREATE TABLE IF NOT EXISTS leases(representation TEXT PRIMARY KEY, holder TEXT, expires REAL);
CREATE TABLE IF NOT EXISTS work_items(id TEXT PRIMARY KEY, reaction TEXT, version TEXT, subject TEXT, part_number TEXT,
  team TEXT, task TEXT, facets TEXT, csn INTEGER, change_set TEXT, state TEXT, claimed_by TEXT, result TEXT,
  note TEXT, updated REAL, change_id TEXT, kind TEXT, item_key TEXT, due REAL);
CREATE INDEX IF NOT EXISTS ix_work_change ON work_items(change_id, item_key);
CREATE TABLE IF NOT EXISTS change_records(change_id TEXT, csn INTEGER, manifest TEXT, hash TEXT,
  PRIMARY KEY(change_id, csn));
CREATE TABLE IF NOT EXISTS directory_requests(id TEXT PRIMARY KEY, at REAL, requester TEXT, ops TEXT, reason TEXT,
  state TEXT, needs_second INTEGER, decided_by TEXT, decided_at REAL, note TEXT);
CREATE TABLE IF NOT EXISTS directory_log(seq INTEGER PRIMARY KEY AUTOINCREMENT, at REAL, actor TEXT, approver TEXT,
  request TEXT, op TEXT, target TEXT, detail TEXT, before_hash TEXT, after_hash TEXT, prev_hash TEXT, hash TEXT);
CREATE INDEX IF NOT EXISTS ix_dirlog_target ON directory_log(target);
CREATE TABLE IF NOT EXISTS disclosures(id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL, principal TEXT, chain TEXT,
  recipient TEXT, purpose TEXT, labels TEXT, manifest TEXT, manifest_hash TEXT, prev_hash TEXT, hash TEXT);
CREATE TRIGGER IF NOT EXISTS t_blobs_upd BEFORE UPDATE ON blobs BEGIN SELECT RAISE(ABORT, 'immutable: blobs'); END;
CREATE TRIGGER IF NOT EXISTS t_blobs_del BEFORE DELETE ON blobs BEGIN SELECT RAISE(ABORT, 'immutable: blobs'); END;
CREATE TABLE IF NOT EXISTS blob_grants(hash TEXT, principal TEXT, PRIMARY KEY(hash, principal));
CREATE TABLE IF NOT EXISTS search_index(entity_id TEXT PRIMARY KEY, type TEXT, part_number TEXT, name TEXT,
  program TEXT, status TEXT, label_class TEXT, readers TEXT, props TEXT, mass_kg REAL, updated_csn INTEGER);
CREATE INDEX IF NOT EXISTS si_pn ON search_index(part_number);
CREATE INDEX IF NOT EXISTS si_type ON search_index(type, status);
CREATE TABLE IF NOT EXISTS saved_queries(owner TEXT, name TEXT, version INTEGER, definition TEXT, created REAL,
  PRIMARY KEY(owner, name));
CREATE TRIGGER IF NOT EXISTS t_disclosures_upd BEFORE UPDATE ON disclosures BEGIN SELECT RAISE(ABORT, 'immutable: disclosures'); END;
CREATE TRIGGER IF NOT EXISTS t_disclosures_del BEFORE DELETE ON disclosures BEGIN SELECT RAISE(ABORT, 'immutable: disclosures'); END;
CREATE TRIGGER IF NOT EXISTS t_assert_upd BEFORE UPDATE ON assertions
  WHEN OLD.to_csn IS NOT NULL OR NEW.value IS NOT OLD.value OR NEW.cited IS NOT OLD.cited
    OR NEW.entity_id IS NOT OLD.entity_id OR NEW.prop IS NOT OLD.prop OR NEW.from_csn IS NOT OLD.from_csn
  BEGIN SELECT RAISE(ABORT, 'immutable: assertion versions cannot be modified'); END;
CREATE TRIGGER IF NOT EXISTS t_assert_del BEFORE DELETE ON assertions
  BEGIN SELECT RAISE(ABORT, 'immutable: assertion versions cannot be deleted'); END;
"""
for _t in ("commits", "releases", "receipts", "tlog", "entities", "change_records", "directory_log"):
    SQLITE_DDL += f"""
CREATE TRIGGER IF NOT EXISTS t_{_t}_upd BEFORE UPDATE ON {_t} BEGIN SELECT RAISE(ABORT, 'immutable: {_t}'); END;
CREATE TRIGGER IF NOT EXISTS t_{_t}_del BEFORE DELETE ON {_t} BEGIN SELECT RAISE(ABORT, 'immutable: {_t}'); END;
"""

PG_DDL = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS entities(id TEXT PRIMARY KEY, domain TEXT, type TEXT, created_csn BIGINT, schema_ver INTEGER);
CREATE TABLE IF NOT EXISTS assertions(entity_id TEXT, prop TEXT, value TEXT, cited TEXT, integrity TEXT,
  schema_ver INTEGER, change_set TEXT, from_csn BIGINT, to_csn BIGINT, PRIMARY KEY(entity_id, prop, from_csn));
CREATE INDEX IF NOT EXISTS ix_assert_val ON assertions(prop, value);
CREATE TABLE IF NOT EXISTS part_numbers(domain TEXT, pn TEXT, entity_id TEXT, csn BIGINT, PRIMARY KEY(domain, pn));
CREATE INDEX IF NOT EXISTS ix_pn_pn ON part_numbers(pn);
CREATE TABLE IF NOT EXISTS change_sets(id TEXT PRIMARY KEY, data TEXT, state TEXT);
CREATE TABLE IF NOT EXISTS approvals(change_set TEXT, approver TEXT, meaning TEXT, bound TEXT, at DOUBLE PRECISION);
CREATE INDEX IF NOT EXISTS ix_approvals_cs ON approvals(change_set);
CREATE TABLE IF NOT EXISTS commits(csn BIGINT PRIMARY KEY, change_set TEXT, ops TEXT, ops_hash TEXT,
  receipts_hash TEXT, prev_hash TEXT, hash TEXT, at DOUBLE PRECISION);
CREATE INDEX IF NOT EXISTS ix_commits_cs ON commits(change_set);
CREATE TABLE IF NOT EXISTS releases(tag TEXT PRIMARY KEY, definition TEXT, view TEXT, label TEXT, csn BIGINT,
  manifest TEXT, merkle_root TEXT);
CREATE INDEX IF NOT EXISTS ix_releases_def ON releases(definition, view, csn);
CREATE TABLE IF NOT EXISTS schema_versions(version INTEGER PRIMARY KEY, doc TEXT, csn BIGINT);
CREATE TABLE IF NOT EXISTS directory(id INTEGER PRIMARY KEY CHECK(id=1), doc TEXT);
CREATE TABLE IF NOT EXISTS revocations(key TEXT PRIMARY KEY, epoch INTEGER, revoked INTEGER);
CREATE TABLE IF NOT EXISTS capabilities(id TEXT PRIMARY KEY, parent TEXT, payload TEXT, sig TEXT);
CREATE TABLE IF NOT EXISTS cap_usage(root TEXT, entity_id TEXT, PRIMARY KEY(root, entity_id));
CREATE TABLE IF NOT EXISTS receipts(id TEXT PRIMARY KEY, change_set TEXT, payload TEXT);
CREATE TABLE IF NOT EXISTS outbox(id BIGSERIAL PRIMARY KEY, csn BIGINT, event TEXT, payload TEXT,
  delivered INTEGER DEFAULT 0, attempts INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS tlog(seq BIGSERIAL PRIMARY KEY, csn BIGINT UNIQUE, commit_hash TEXT, head TEXT);
CREATE TABLE IF NOT EXISTS idempotency(key TEXT PRIMARY KEY, request_hash TEXT, outcome TEXT);
CREATE TABLE IF NOT EXISTS external_confirmations(change_set TEXT, system TEXT, data TEXT);
CREATE TABLE IF NOT EXISTS blobs(hash TEXT PRIMARY KEY, size BIGINT, media_type TEXT, data BYTEA);
CREATE TABLE IF NOT EXISTS blob_grants(hash TEXT, principal TEXT, PRIMARY KEY(hash, principal));
CREATE TABLE IF NOT EXISTS search_index(entity_id TEXT PRIMARY KEY, type TEXT, part_number TEXT, name TEXT,
  program TEXT, status TEXT, label_class TEXT, readers TEXT[], props JSONB, mass_kg DOUBLE PRECISION,
  updated_csn BIGINT);
CREATE TABLE IF NOT EXISTS saved_queries(owner TEXT, name TEXT, version INTEGER, definition TEXT,
  created DOUBLE PRECISION, PRIMARY KEY(owner, name));
CREATE TABLE IF NOT EXISTS leases(representation TEXT PRIMARY KEY, holder TEXT, expires DOUBLE PRECISION);
CREATE TABLE IF NOT EXISTS work_items(id TEXT PRIMARY KEY, reaction TEXT, version TEXT, subject TEXT, part_number TEXT,
  team TEXT, task TEXT, facets TEXT, csn BIGINT, change_set TEXT, state TEXT, claimed_by TEXT, result TEXT,
  note TEXT, updated DOUBLE PRECISION, change_id TEXT, kind TEXT, item_key TEXT, due DOUBLE PRECISION);
CREATE INDEX IF NOT EXISTS ix_work_change ON work_items(change_id, item_key);
CREATE TABLE IF NOT EXISTS change_records(change_id TEXT, csn BIGINT, manifest TEXT, hash TEXT,
  PRIMARY KEY(change_id, csn));
CREATE TABLE IF NOT EXISTS directory_requests(id TEXT PRIMARY KEY, at DOUBLE PRECISION, requester TEXT, ops TEXT,
  reason TEXT, state TEXT, needs_second INTEGER, decided_by TEXT, decided_at DOUBLE PRECISION, note TEXT);
CREATE TABLE IF NOT EXISTS directory_log(seq BIGSERIAL PRIMARY KEY, at DOUBLE PRECISION, actor TEXT, approver TEXT,
  request TEXT, op TEXT, target TEXT, detail TEXT, before_hash TEXT, after_hash TEXT, prev_hash TEXT, hash TEXT);
CREATE INDEX IF NOT EXISTS ix_dirlog_target ON directory_log(target);
CREATE TABLE IF NOT EXISTS disclosures(id BIGSERIAL PRIMARY KEY, at DOUBLE PRECISION, principal TEXT, chain TEXT,
  recipient TEXT, purpose TEXT, labels TEXT, manifest TEXT, manifest_hash TEXT, prev_hash TEXT, hash TEXT);
CREATE OR REPLACE FUNCTION sor_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
  BEGIN RAISE EXCEPTION 'immutable: %', TG_TABLE_NAME; END $$;
CREATE OR REPLACE FUNCTION sor_assert_guard() RETURNS trigger LANGUAGE plpgsql AS $$
  BEGIN
    IF OLD.to_csn IS NOT NULL OR NEW.value IS DISTINCT FROM OLD.value OR NEW.cited IS DISTINCT FROM OLD.cited
       OR NEW.entity_id <> OLD.entity_id OR NEW.prop <> OLD.prop OR NEW.from_csn <> OLD.from_csn THEN
      RAISE EXCEPTION 'immutable: assertion versions cannot be modified';
    END IF;
    RETURN NEW;
  END $$;
CREATE OR REPLACE TRIGGER t_assert_upd BEFORE UPDATE ON assertions FOR EACH ROW EXECUTE FUNCTION sor_assert_guard();
CREATE OR REPLACE TRIGGER t_assert_del BEFORE DELETE ON assertions FOR EACH ROW EXECUTE FUNCTION sor_immutable();
"""
PG_DDL += ("CREATE OR REPLACE TRIGGER t_blobs_guard BEFORE UPDATE OR DELETE ON blobs "
           "FOR EACH ROW EXECUTE FUNCTION sor_immutable();\n")
for _t in ("commits", "releases", "receipts", "tlog", "entities", "disclosures", "change_records",
           "directory_log"):
    PG_DDL += (f"CREATE OR REPLACE TRIGGER t_{_t}_guard BEFORE UPDATE OR DELETE ON {_t} "
               f"FOR EACH ROW EXECUTE FUNCTION sor_immutable();\n")


class SQLiteBackend:
    name = "sqlite"
    IntegrityError = sqlite3.IntegrityError
    DatabaseError = sqlite3.DatabaseError
    Retryable = ()  # single writer: no serialization failures

    def __init__(self, path):
        self.conn = sqlite3.connect(path, timeout=60, isolation_level=None, check_same_thread=False)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=60000")

    def init_schema(self):
        if self.conn.execute("SELECT 1 FROM sqlite_master WHERE name='directory_log'").fetchone():
            return
        have = {r[1] for r in self.conn.execute("PRAGMA table_info(work_items)")}
        if have:                                         # a database from before docs/15: add the new columns
            for col, kind in WORK_ITEM_COLUMNS:
                if col not in have:
                    self.conn.execute(f"ALTER TABLE work_items ADD COLUMN {col} {kind}")
        self.conn.executescript(SQLITE_DDL)

    def execute(self, sql, params=()):
        return self.conn.execute(sql, params)

    def begin_write(self, kernel):
        self.conn.execute("BEGIN IMMEDIATE")

    def lock_xact(self, key):
        """Serialize a non-commit append (e.g. the disclosure ledger); BEGIN IMMEDIATE already excludes writers."""

    def fresh(self, sql, params=()):
        """Read the latest committed state inside a write transaction (single writer: the transaction sees it)."""
        return self.conn.execute(sql, params)

    def snapshot_head(self, kernel):
        return kernel.head()

    def sequence(self, kernel):
        """Return (csn, prev_hash) for the commit being written. Called inside the write transaction."""
        prev = self.conn.execute("SELECT csn, hash FROM commits ORDER BY csn DESC LIMIT 1").fetchone()
        return ((prev[0] if prev else 0) + 1), (prev[1] if prev else None)

    def commit(self):
        self.conn.execute("COMMIT")

    def rollback(self):
        if self.conn.in_transaction:
            self.conn.execute("ROLLBACK")

    def bulk_insert(self, table, columns, rows):
        marks = ",".join("?" * len(columns))
        self.conn.execute("BEGIN")
        self.conn.executemany(f"INSERT INTO {table}({','.join(columns)}) VALUES ({marks})", rows)
        self.conn.execute("COMMIT")
        self.conn.execute("ANALYZE")

    def checkpoint(self):
        self.conn.execute("PRAGMA wal_checkpoint(FULL)")

    def drop_trigger(self, name, table):
        self.conn.execute(f"DROP TRIGGER {name}")

    def close(self):
        self.conn.close()


class PostgresBackend:
    name = "postgres"

    def __init__(self, url, mode="pg-parallel"):
        import psycopg  # optional dependency, only needed for this backend
        from psycopg import errors
        self.psycopg = psycopg
        self.IntegrityError = psycopg.IntegrityError
        self.DatabaseError = psycopg.DatabaseError
        self.Retryable = (errors.SerializationFailure, errors.DeadlockDetected)
        if mode not in ("pg-serial", "pg-parallel"):
            raise ValueError(f"unknown postgres mode {mode}")
        self.mode = mode
        self.url = url
        self.conn = psycopg.connect(url, autocommit=True)
        # SSI takes relation-level predicate locks for sequential scans; on small or skewed tables that
        # makes unrelated serializable transactions conflict. Prefer index scans (PostgreSQL docs, 13.2.3).
        self.conn.execute("SET enable_seqscan = off")
        self.conn.execute("SET enable_bitmapscan = off")   # bitmap heap scans lock whole heap pages
        self._side = None
        self._session_lock = False
        self._head_at_begin = None
        self._in_tx = False

    @staticmethod
    def _translate(sql):
        return sql.replace("%", "%%").replace("?", "%s")

    def init_schema(self):
        # Skip DDL when the schema exists: CREATE OR REPLACE TRIGGER takes table locks that would stall
        # in-flight commits every time a new kernel process connects.
        if self.conn.execute("SELECT to_regclass('directory_log') IS NOT NULL").fetchone()[0]:
            return
        with self.conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_lock(%s)", (COMMIT_LOCK_KEY + 1,))   # serialize concurrent DDL
            try:
                cur.execute("ALTER TABLE IF EXISTS work_items " + ", ".join(     # databases from before docs/15
                    f"ADD COLUMN IF NOT EXISTS {col} {'DOUBLE PRECISION' if kind == 'REAL' else kind}"
                    for col, kind in WORK_ITEM_COLUMNS))
                cur.execute(PG_DDL)
            finally:
                cur.execute("SELECT pg_advisory_unlock(%s)", (COMMIT_LOCK_KEY + 1,))

    def execute(self, sql, params=()):
        if params:
            return self.conn.execute(self._translate(sql), tuple(params))
        return self.conn.execute(sql)

    def side(self):
        """Autocommit side connection: always sees the latest committed state."""
        if self._side is None:
            self._side = self.psycopg.connect(self.url, autocommit=True)
        return self._side

    def begin_write(self, kernel):
        if self.mode == "pg-serial":
            self.conn.execute("SELECT pg_advisory_lock(%s)", (COMMIT_LOCK_KEY,))
            self._session_lock = True
            self._head_at_begin = None
        else:
            # Read the head *before* BEGIN so the transaction takes no SIRead lock on `commits`
            # (otherwise every concurrent commit would rw-conflict with every other one).
            self._head_at_begin = self.side().execute("SELECT COALESCE(MAX(csn), 0) FROM commits").fetchone()[0]
        self.conn.execute("BEGIN ISOLATION LEVEL SERIALIZABLE")
        self._in_tx = True

    def snapshot_head(self, kernel):
        if self.mode == "pg-serial":
            return kernel.head()
        return self._head_at_begin

    def lock_xact(self, key):
        self.conn.execute("SELECT pg_advisory_xact_lock(%s)", (key,))

    def fresh(self, sql, params=()):
        """Latest committed state after taking a lock: the SERIALIZABLE snapshot may predate the wait."""
        if self.mode == "pg-serial":
            return self.execute(sql, params)
        return self.side().execute(self._translate(sql), tuple(params))

    def sequence(self, kernel):
        if self.mode == "pg-serial":
            prev = self.conn.execute("SELECT csn, hash FROM commits ORDER BY csn DESC LIMIT 1").fetchone()
        else:
            # Transaction-level advisory lock: held until COMMIT/ROLLBACK, so csn order = commit order.
            self.conn.execute("SELECT pg_advisory_xact_lock(%s)", (COMMIT_LOCK_KEY,))
            prev = self.side().execute("SELECT csn, hash FROM commits ORDER BY csn DESC LIMIT 1").fetchone()
        return ((prev[0] if prev else 0) + 1), (prev[1] if prev else None)

    def _release(self):
        if self._session_lock:
            self.conn.execute("SELECT pg_advisory_unlock(%s)", (COMMIT_LOCK_KEY,))
            self._session_lock = False

    def commit(self):
        try:
            self.conn.execute("COMMIT")
        finally:
            self._in_tx = False
            self._release()

    def rollback(self):
        try:
            if self._in_tx:
                self.conn.execute("ROLLBACK")
        finally:
            self._in_tx = False
            self._release()

    def bulk_insert(self, table, columns, rows):
        with self.conn.cursor() as cur:
            with cur.copy(f"COPY {table} ({','.join(columns)}) FROM STDIN") as cp:
                for r in rows:
                    cp.write_row(r)
        self.conn.execute(f"ANALYZE {table}")

    def checkpoint(self):
        pass

    def drop_trigger(self, name, table):
        target = {"t_assert_upd": "t_assert_upd"}.get(name, name)
        self.conn.execute(f"DROP TRIGGER {target} ON {table}")

    def close(self):
        for c in (self.conn, self._side):
            if c is not None:
                c.close()


def open_backend(target, pg_mode=None):
    if isinstance(target, str) and target.startswith(("postgresql://", "postgres://")):
        import os
        return PostgresBackend(target, mode=pg_mode or os.environ.get("SOR_PG_MODE", "pg-parallel"))
    return SQLiteBackend(target)


def backoff(attempt):
    time.sleep(min(0.05, 0.002 * (2 ** attempt)))
