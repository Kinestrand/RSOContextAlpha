from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


SCHEMA_VERSION = 7
# Compatible revisions on top of SCHEMA_VERSION. Older code still opens a
# ledger at a higher revision (its guard only reads schema_version), so a
# revision migration never breaks MCP servers that are already running.
# Revision 8: porter-stemmed FTS with a prefix index.
SCHEMA_REVISION = 8
# Revision 9 (optional, new ledgers only): contentless chunk_fts so the FTS
# index no longer stores a second copy of every chunk's text. Existing ledgers
# keep their content-storing table; older 0.10/0.11 code reads chunk_fts.text.
FTS_CONTENTLESS_REVISION = 9


class SchemaVersionError(ValueError):
    """Raised when the on-disk schema is newer than this code."""


class ClosingConnection(sqlite3.Connection):
    """A sqlite connection whose context manager also releases the file handle."""

    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


FTS_SQL = """
CREATE VIRTUAL TABLE IF NOT EXISTS chunk_fts USING fts5(
    text,
    heading,
    path,
    project_id,
    chunk_id UNINDEXED,
    tokenize='porter unicode61 remove_diacritics 2',
    prefix='4'
);
"""

FTS_CONTENTLESS_SQL = """
CREATE VIRTUAL TABLE IF NOT EXISTS chunk_fts USING fts5(
    text,
    heading,
    path,
    project_id,
    chunk_id UNINDEXED,
    content='',
    contentless_delete=1,
    tokenize='porter unicode61 remove_diacritics 2',
    prefix='4'
);
"""


def contentless_fts_supported() -> bool:
    """contentless_delete=1 needs SQLite 3.43 or newer."""
    return sqlite3.sqlite_version_info >= (3, 43, 0)


def chunk_fts_is_contentless(connection: sqlite3.Connection) -> bool:
    sql = _chunk_fts_sql(connection) or ""
    compact = "".join(sql.split()).lower()
    return "content=''" in compact or 'content=""' in compact

SCHEMA_SQL = r"""
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    canonical_key TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    scope TEXT NOT NULL DEFAULT 'project',
    kind TEXT NOT NULL,
    git_remote TEXT,
    git_root_commit TEXT,
    structure_hash TEXT,
    corpus_version INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS project_aliases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL REFERENCES projects(id),
    agent TEXT NOT NULL,
    external_id TEXT,
    resolved_path TEXT,
    match_method TEXT NOT NULL,
    match_confidence REAL NOT NULL,
    identity_json TEXT NOT NULL,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    UNIQUE(agent, external_id),
    UNIQUE(agent, resolved_path)
);

CREATE TABLE IF NOT EXISTS possible_project_matches (
    left_project_id TEXT NOT NULL REFERENCES projects(id),
    right_project_id TEXT NOT NULL REFERENCES projects(id),
    score REAL NOT NULL,
    evidence_json TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    PRIMARY KEY(left_project_id, right_project_id)
);

CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL REFERENCES projects(id),
    resolved_path TEXT NOT NULL,
    relative_path TEXT NOT NULL,
    media_type TEXT NOT NULL,
    current_hash TEXT,
    size_bytes INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    UNIQUE(project_id, resolved_path)
);

CREATE TABLE IF NOT EXISTS source_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id INTEGER NOT NULL REFERENCES sources(id),
    content_hash TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    text_length INTEGER NOT NULL,
    UNIQUE(source_id, content_hash)
);

CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_version_id INTEGER NOT NULL REFERENCES source_versions(id),
    ordinal INTEGER NOT NULL,
    line_start INTEGER NOT NULL,
    line_end INTEGER NOT NULL,
    heading TEXT,
    text TEXT NOT NULL,
    chunk_hash TEXT NOT NULL,
    UNIQUE(source_version_id, ordinal)
);

CREATE TABLE IF NOT EXISTS nodes (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    kind TEXT NOT NULL,
    canonical_name TEXT NOT NULL,
    display_name TEXT NOT NULL,
    trust_state TEXT NOT NULL,
    properties_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(project_id, kind, canonical_name)
);

CREATE TABLE IF NOT EXISTS edges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL REFERENCES projects(id),
    subject_id TEXT NOT NULL REFERENCES nodes(id),
    predicate TEXT NOT NULL,
    object_id TEXT NOT NULL REFERENCES nodes(id),
    trust_state TEXT NOT NULL,
    evidence_chunk_id INTEGER REFERENCES chunks(id),
    rule_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(subject_id, predicate, object_id, evidence_chunk_id, rule_id)
);

CREATE TABLE IF NOT EXISTS claims (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    normalized_text TEXT NOT NULL,
    display_text TEXT NOT NULL,
    trust_state TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(project_id, normalized_text)
);

CREATE TABLE IF NOT EXISTS claim_evidence (
    claim_id TEXT NOT NULL REFERENCES claims(id),
    chunk_id INTEGER NOT NULL REFERENCES chunks(id),
    relation TEXT NOT NULL DEFAULT 'states',
    PRIMARY KEY(claim_id, chunk_id, relation)
);

CREATE TABLE IF NOT EXISTS validations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    claim_id TEXT NOT NULL REFERENCES claims(id),
    validator TEXT NOT NULL,
    result TEXT NOT NULL,
    details_json TEXT NOT NULL,
    observed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    query_text TEXT NOT NULL,
    corpus_version INTEGER NOT NULL,
    config_json TEXT NOT NULL,
    packet_json TEXT NOT NULL,
    packet_hash TEXT NOT NULL,
    elapsed_ms REAL NOT NULL,
    created_at TEXT NOT NULL,
    remaining_budget INTEGER,
    agent TEXT
);

CREATE TABLE IF NOT EXISTS run_budgets (
    project_id TEXT NOT NULL REFERENCES projects(id),
    agent TEXT NOT NULL,
    remaining INTEGER NOT NULL,
    initial INTEGER NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(project_id, agent)
);

CREATE TABLE IF NOT EXISTS cache (
    cache_key TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    corpus_version INTEGER NOT NULL,
    packet_json TEXT NOT NULL,
    packet_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_used_at TEXT NOT NULL,
    hit_count INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_aliases_project ON project_aliases(project_id);
CREATE INDEX IF NOT EXISTS idx_aliases_path ON project_aliases(resolved_path);
CREATE INDEX IF NOT EXISTS idx_sources_project_active ON sources(project_id, active);
CREATE INDEX IF NOT EXISTS idx_versions_source ON source_versions(source_id);
CREATE INDEX IF NOT EXISTS idx_chunks_version ON chunks(source_version_id);
CREATE INDEX IF NOT EXISTS idx_nodes_project_kind ON nodes(project_id, kind);
CREATE INDEX IF NOT EXISTS idx_edges_project_subject ON edges(project_id, subject_id);
CREATE INDEX IF NOT EXISTS idx_edges_project_object ON edges(project_id, object_id);
CREATE INDEX IF NOT EXISTS idx_claims_project_state ON claims(project_id, trust_state);
CREATE INDEX IF NOT EXISTS idx_claim_evidence_claim ON claim_evidence(claim_id);
CREATE INDEX IF NOT EXISTS idx_validations_claim ON validations(claim_id, id);
CREATE INDEX IF NOT EXISTS idx_runs_project_created ON runs(project_id, created_at);
""" + FTS_SQL

# v7: lookups that used to scan whole tables on large ledgers.
REFERENCE_INDEXES = {
    "idx_edges_subject": "CREATE INDEX IF NOT EXISTS idx_edges_subject ON edges(subject_id)",
    "idx_edges_object": "CREATE INDEX IF NOT EXISTS idx_edges_object ON edges(object_id)",
    "idx_edges_evidence_chunk": "CREATE INDEX IF NOT EXISTS idx_edges_evidence_chunk ON edges(evidence_chunk_id)",
}


def ensure_reference_indexes(connection: sqlite3.Connection) -> list[str]:
    """Index the edge columns that foreign keys point through.

    Without them every deleted node or chunk makes SQLite scan all edges to
    check references, which turns a project cleanup into hours of lock time.
    Additive and idempotent, so it needs no schema-version bump.
    """
    present = {
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='edges'"
        )
    }
    created = []
    for name, sql in REFERENCE_INDEXES.items():
        if name not in present:
            connection.execute(sql)
            created.append(name)
    if created:
        connection.commit()
    return created


V7_SQL = """
CREATE TABLE IF NOT EXISTS chunk_fts_map (
    chunk_id INTEGER NOT NULL,
    fts_rowid INTEGER NOT NULL,
    PRIMARY KEY(chunk_id, fts_rowid)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_nodes_project_name ON nodes(project_id, canonical_name);
CREATE INDEX IF NOT EXISTS idx_claim_evidence_chunk ON claim_evidence(chunk_id);
CREATE INDEX IF NOT EXISTS idx_cache_project ON cache(project_id);
CREATE INDEX IF NOT EXISTS idx_runs_agent_created ON runs(agent, created_at);
CREATE INDEX IF NOT EXISTS idx_runs_query ON runs(project_id, query_text);
"""


def json_text(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def read_schema_version(connection: sqlite3.Connection) -> int | None:
    try:
        row = connection.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    except sqlite3.OperationalError:
        return None
    if row is None:
        return None
    value = row[0] if not isinstance(row, sqlite3.Row) else row["value"]
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _chunk_fts_sql(connection: sqlite3.Connection) -> str | None:
    row = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type IN ('table','view') AND name='chunk_fts'"
    ).fetchone()
    return None if row is None else str(row[0] or "")


def _chunk_fts_is_v3(connection: sqlite3.Connection) -> bool:
    sql = _chunk_fts_sql(connection)
    if not sql:
        return False
    # v3 indexes project_id (must not be marked UNINDEXED) and keeps chunk_id UNINDEXED.
    compact = " ".join(sql.split())
    if "project_id UNINDEXED" in compact:
        return False
    return "chunk_id UNINDEXED" in compact and "project_id" in compact


def rebuild_chunk_fts_v3(connection: sqlite3.Connection) -> None:
    """Rebuild chunk_fts with project_id as an INDEXED FTS column."""
    connection.execute("DROP TABLE IF EXISTS chunk_fts")
    connection.executescript(FTS_SQL)
    connection.execute(
        """
        INSERT INTO chunk_fts(text, heading, path, project_id, chunk_id)
        SELECT c.text, COALESCE(c.heading, ''), s.relative_path, s.project_id, c.id
        FROM chunks c
        JOIN source_versions v ON v.id = c.source_version_id
        JOIN sources s ON s.id = v.source_id
        """
    )
    connection.execute("CREATE TABLE IF NOT EXISTS chunk_fts_map (chunk_id INTEGER NOT NULL, fts_rowid INTEGER NOT NULL, PRIMARY KEY(chunk_id, fts_rowid)) WITHOUT ROWID")
    connection.execute("DELETE FROM chunk_fts_map")
    connection.execute("INSERT OR IGNORE INTO chunk_fts_map(chunk_id, fts_rowid) SELECT chunk_id, rowid FROM chunk_fts")


def _write_schema_version(connection: sqlite3.Connection, version: int) -> None:
    # Never lower an existing schema_version, even if a caller passes a smaller value.
    connection.execute(
        "INSERT INTO meta(key, value) VALUES('schema_version', ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value "
        "WHERE CAST(meta.value AS INTEGER) < CAST(excluded.value AS INTEGER)",
        (str(version),),
    )


def _column_names(connection: sqlite3.Connection, table: str) -> set[str]:
    return {str(row[1]) for row in connection.execute(f"PRAGMA table_info({table})")}


def _migrate_v4(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS run_budgets (
            project_id TEXT NOT NULL REFERENCES projects(id),
            agent TEXT NOT NULL,
            remaining INTEGER NOT NULL,
            initial INTEGER NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY(project_id, agent)
        )
        """
    )
    tables = {
        str(row[0])
        for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    if "runs" in tables and "remaining_budget" not in _column_names(connection, "runs"):
        connection.execute("ALTER TABLE runs ADD COLUMN remaining_budget INTEGER")


def _migrate_v5(connection: sqlite3.Connection) -> None:
    # Stamp only. Do not wipe stored chunk bodies; compact-pointers is the explicit clean.
    del connection


def _migrate_v6(connection: sqlite3.Connection) -> None:
    # Budgets used to start at 8 for every agent automatically and never refill.
    # They are opt-in now, so drop the rows that only hold that old default.
    connection.execute("DELETE FROM run_budgets WHERE initial = 8")


def _migrate_v7(connection: sqlite3.Connection) -> None:
    """Agent attribution on runs, an FTS rowid map, and lookup indexes.

    Additive only: no evidence row is rewritten or removed.
    """
    if "agent" not in _column_names(connection, "runs"):
        connection.execute("ALTER TABLE runs ADD COLUMN agent TEXT")
    connection.executescript(V7_SQL)
    mapped = connection.execute("SELECT 1 FROM chunk_fts_map LIMIT 1").fetchone()
    if mapped is None:
        if chunk_fts_is_contentless(connection):
            connection.execute(
                "INSERT OR IGNORE INTO chunk_fts_map(chunk_id, fts_rowid) "
                "SELECT rowid, rowid FROM chunk_fts WHERE EXISTS (SELECT 1 FROM chunks c WHERE c.id = chunk_fts.rowid)"
            )
        else:
            connection.execute(
                "INSERT OR IGNORE INTO chunk_fts_map(chunk_id, fts_rowid) "
                "SELECT chunk_id, rowid FROM chunk_fts WHERE chunk_id IS NOT NULL"
            )
    connection.execute("ANALYZE")


def _chunk_fts_is_v8(connection: sqlite3.Connection) -> bool:
    sql = _chunk_fts_sql(connection) or ""
    return "porter" in sql and "prefix" in sql


def read_schema_revision(connection: sqlite3.Connection) -> int:
    try:
        row = connection.execute("SELECT value FROM meta WHERE key='schema_revision'").fetchone()
    except sqlite3.OperationalError:
        return 0
    try:
        return int(row[0]) if row is not None else 0
    except (TypeError, ValueError):
        return 0


def _ensure_revision(connection: sqlite3.Connection) -> None:
    if read_schema_revision(connection) >= SCHEMA_REVISION:
        return
    if connection.in_transaction:
        connection.commit()
    connection.execute("BEGIN IMMEDIATE")
    if read_schema_revision(connection) < SCHEMA_REVISION:
        _migrate_v8(connection)
        connection.execute(
            "INSERT INTO meta(key, value) VALUES('schema_revision', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(SCHEMA_REVISION),),
        )
    connection.commit()


def _migrate_v8(connection: sqlite3.Connection) -> dict[str, int]:
    """Porter stemming and a prefix index on chunk_fts.

    Indexed text is copied from the existing FTS table (chunk bodies are
    pointers, so ``chunks.text`` is usually empty). Rows whose chunk no longer
    exists are dropped on the way. The rowid map is rebuilt.
    """
    if _chunk_fts_is_v8(connection):
        return {"copied": 0, "skipped": 1}
    connection.execute("DROP TABLE IF EXISTS chunk_fts_v8")
    connection.execute(FTS_SQL.replace("IF NOT EXISTS chunk_fts", "chunk_fts_v8"))
    connection.execute(
        "INSERT INTO chunk_fts_v8(text, heading, path, project_id, chunk_id) "
        "SELECT f.text, f.heading, f.path, f.project_id, f.chunk_id FROM chunk_fts f "
        "WHERE EXISTS (SELECT 1 FROM chunks c WHERE c.id = f.chunk_id)"
    )
    copied = int(connection.execute("SELECT COUNT(*) FROM chunk_fts_v8").fetchone()[0])
    connection.execute("DROP TABLE chunk_fts")
    connection.execute("ALTER TABLE chunk_fts_v8 RENAME TO chunk_fts")
    connection.execute("DELETE FROM chunk_fts_map")
    connection.execute(
        "INSERT OR IGNORE INTO chunk_fts_map(chunk_id, fts_rowid) "
        "SELECT chunk_id, rowid FROM chunk_fts WHERE chunk_id IS NOT NULL"
    )
    connection.execute("INSERT INTO chunk_fts(chunk_fts) VALUES('optimize')")
    return {"copied": copied, "skipped": 0}


def fts_rowids_for_chunks(connection: sqlite3.Connection, chunk_ids: list[int]) -> list[int]:
    """FTS rowids for chunk ids, without scanning the FTS table."""
    rowids: list[int] = []
    for batch in batched(chunk_ids, sql_batch_size(connection)):
        placeholders = ",".join("?" for _ in batch)
        rowids.extend(
            int(row[0])
            for row in connection.execute(
                f"SELECT fts_rowid FROM chunk_fts_map WHERE chunk_id IN ({placeholders})", batch
            )
        )
    return rowids


def delete_fts_for_chunks(connection: sqlite3.Connection, chunk_ids: list[int]) -> int:
    """Delete FTS rows for chunk ids in bounded batches (no SQL-variable overflow)."""
    rowids = fts_rowids_for_chunks(connection, chunk_ids)
    size = sql_batch_size(connection)
    for batch in batched(rowids, size):
        placeholders = ",".join("?" for _ in batch)
        connection.execute(f"DELETE FROM chunk_fts WHERE rowid IN ({placeholders})", batch)
    for batch in batched(chunk_ids, size):
        placeholders = ",".join("?" for _ in batch)
        connection.execute(f"DELETE FROM chunk_fts_map WHERE chunk_id IN ({placeholders})", batch)
    return len(rowids)


def insert_fts(
    connection: sqlite3.Connection,
    *,
    text: str,
    heading: str,
    path: str,
    project_id: str,
    chunk_id: int,
) -> None:
    if chunk_fts_is_contentless(connection):
        # Contentless rows cannot return their UNINDEXED chunk_id, so use the
        # chunk id as the FTS rowid; the map can then be rebuilt from rowids.
        cursor = connection.execute(
            "INSERT INTO chunk_fts(rowid,text,heading,path,project_id,chunk_id) VALUES(?,?,?,?,?,?)",
            (int(chunk_id), text, heading, path, project_id, chunk_id),
        )
        fts_rowid = int(chunk_id)
    else:
        cursor = connection.execute(
            "INSERT INTO chunk_fts(text,heading,path,project_id,chunk_id) VALUES(?,?,?,?,?)",
            (text, heading, path, project_id, chunk_id),
        )
        fts_rowid = int(cursor.lastrowid)
    connection.execute(
        "INSERT OR IGNORE INTO chunk_fts_map(chunk_id, fts_rowid) VALUES(?,?)",
        (int(chunk_id), fts_rowid),
    )


SQL_BATCH = 500


def sql_batch_size(connection: sqlite3.Connection, reserve: int = 8) -> int:
    """Largest safe IN-list size for this connection (builds differ: 999, 32766, 250000)."""
    try:
        limit = int(connection.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER))
    except (AttributeError, sqlite3.Error):
        limit = 999
    return max(1, min(SQL_BATCH, limit - reserve))


def batched(values, size: int = SQL_BATCH):
    """Yield lists of at most ``size`` items so IN (...) never hits SQLite's variable limit."""
    items = list(values)
    for offset in range(0, len(items), size):
        yield items[offset : offset + size]


def _migrate(connection: sqlite3.Connection, from_version: int) -> None:
    if from_version < 2:
        connection.executescript(SCHEMA_SQL)
    if from_version < 3 or not _chunk_fts_is_v3(connection):
        rebuild_chunk_fts_v3(connection)
    if from_version < 4:
        _migrate_v4(connection)
    if from_version < 5:
        _migrate_v5(connection)
    if from_version < 6:
        _migrate_v6(connection)
    if from_version < 7:
        _migrate_v7(connection)
    _write_schema_version(connection, SCHEMA_VERSION)


class Database:
    def __init__(self, path: str | Path):
        self.path = Path(path).expanduser().resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30, factory=ClosingConnection)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA synchronous = NORMAL")
        connection.execute("PRAGMA busy_timeout = 30000")
        # Read-heavy ledger: a larger page cache, in-memory temp B-trees, and
        # memory-mapped reads cut query I/O on multi-GB databases.
        connection.execute("PRAGMA cache_size = -65536")
        connection.execute("PRAGMA temp_store = MEMORY")
        connection.execute("PRAGMA mmap_size = 268435456")
        return connection

    def initialize(self) -> None:
        with self.connect() as connection:
            self._initialize_schema(connection)
            _ensure_revision(connection)

    def _initialize_schema(self, connection: sqlite3.Connection) -> None:
        if True:
            has_meta = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'"
            ).fetchone()
            if has_meta is None:
                connection.executescript(SCHEMA_SQL)
                if contentless_fts_supported():
                    connection.execute("DROP TABLE IF EXISTS chunk_fts")
                    connection.executescript(FTS_CONTENTLESS_SQL)
                    connection.execute(
                        "INSERT OR IGNORE INTO meta(key, value) VALUES('schema_revision', ?)",
                        (str(FTS_CONTENTLESS_REVISION),),
                    )
                connection.executescript(V7_SQL)
                ensure_reference_indexes(connection)
                _write_schema_version(connection, SCHEMA_VERSION)
                connection.execute(
                    "INSERT OR IGNORE INTO meta(key, value) VALUES('created_by', 'rso-context-alpha')"
                )
                return

            db_version = read_schema_version(connection)
            if db_version is None:
                connection.executescript(SCHEMA_SQL)
                if not _chunk_fts_is_v3(connection):
                    rebuild_chunk_fts_v3(connection)
                _migrate_v7(connection)
                ensure_reference_indexes(connection)
                _write_schema_version(connection, SCHEMA_VERSION)
                connection.execute(
                    "INSERT OR IGNORE INTO meta(key, value) VALUES('created_by', 'rso-context-alpha')"
                )
                return

            if db_version > SCHEMA_VERSION:
                raise SchemaVersionError(
                    f"Database schema_version {db_version} is newer than code version {SCHEMA_VERSION}"
                )
            if db_version < SCHEMA_VERSION:
                # One migrator at a time: take the write lock, then re-check.
                if connection.in_transaction:
                    connection.commit()
                connection.execute("BEGIN IMMEDIATE")
                current = read_schema_version(connection) or db_version
                if current < SCHEMA_VERSION:
                    _migrate(connection, current)
                connection.commit()
            ensure_reference_indexes(connection)
            connection.execute(
                "INSERT OR IGNORE INTO meta(key, value) VALUES('created_by', 'rso-context-alpha')"
            )

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        connection = self.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def stats(self) -> dict[str, object]:
        self.initialize()
        tables = [
            "projects",
            "project_aliases",
            "possible_project_matches",
            "sources",
            "source_versions",
            "chunks",
            "nodes",
            "edges",
            "claims",
            "claim_evidence",
            "validations",
            "runs",
            "run_budgets",
            "cache",
        ]
        with self.connect() as connection:
            counts = {
                table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in tables
            }
            project_rows = connection.execute(
                "SELECT id, display_name, scope, corpus_version FROM projects ORDER BY display_name"
            ).fetchall()
            db_schema_version = read_schema_version(connection)
            db_schema_revision = read_schema_revision(connection)
        return {
            "database": str(self.path),
            "schema_version": db_schema_version,
            "db_schema_version": db_schema_version,
            "code_schema_version": SCHEMA_VERSION,
            "schema_revision": db_schema_revision,
            "code_schema_revision": SCHEMA_REVISION,
            "counts": counts,
            "projects": [dict(row) for row in project_rows],
        }
