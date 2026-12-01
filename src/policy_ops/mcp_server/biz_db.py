from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
import sqlite3
import json

from policy_ops.domain.dataset_adapter import DatasetAdapter
from policy_ops.domain.models import WriteDecision, digest


def connect(path: str | Path, busy_timeout_ms: int = 5000) -> sqlite3.Connection:
    db = sqlite3.connect(path, timeout=busy_timeout_ms / 1000, isolation_level=None)
    db.execute(f"PRAGMA busy_timeout={busy_timeout_ms:d}")
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA synchronous=NORMAL")
    return db


@contextmanager
def write_transaction(db: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    db.execute("BEGIN IMMEDIATE")
    try:
        yield db
        db.execute("COMMIT")
    finally:
        if db.in_transaction:
            db.execute("ROLLBACK")


CORE_TABLES = (
    """CREATE TABLE IF NOT EXISTS policy_docs (
        doc_id TEXT PRIMARY KEY NOT NULL, policy_code TEXT NOT NULL, version TEXT NOT NULL,
        effective_from TEXT NOT NULL, effective_to TEXT, status TEXT NOT NULL,
        content_md TEXT NOT NULL, UNIQUE(policy_code, version))""",
    """CREATE TABLE IF NOT EXISTS memories (
        mem_id TEXT PRIMARY KEY NOT NULL, user_id TEXT NOT NULL, session_id TEXT NOT NULL,
        scope TEXT NOT NULL, key TEXT NOT NULL, value_json TEXT NOT NULL,
        updated_at TEXT NOT NULL, expires_at TEXT)""",
    """CREATE TABLE IF NOT EXISTS action_idempotency (
        idempotency_key TEXT PRIMARY KEY NOT NULL, thread_id TEXT NOT NULL,
        action_name TEXT NOT NULL, policy_version_id TEXT NOT NULL, args_hash TEXT NOT NULL,
        status TEXT NOT NULL, receipt_json TEXT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""",
    """CREATE TABLE IF NOT EXISTS sse_events (
        event_id INTEGER PRIMARY KEY AUTOINCREMENT, thread_id TEXT NOT NULL,
        event_type TEXT NOT NULL, payload_json TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""",
    """CREATE UNIQUE INDEX IF NOT EXISTS idx_memory_scope_key
       ON memories(user_id, session_id, scope, key)""",
    """CREATE INDEX IF NOT EXISTS idx_sse_events_thread_event ON sse_events(thread_id, event_id)""",
)


def initialize(db: sqlite3.Connection, adapter: DatasetAdapter | None = None) -> None:
    db.execute("PRAGMA journal_mode=WAL")
    with write_transaction(db):
        for statement in CORE_TABLES:
            db.execute(statement)
        if adapter is not None:
            adapter.initialize(db)


def claim_action(db: sqlite3.Connection, decision: WriteDecision) -> None:
    """Claim before business writes in the same transaction. Duplicate claims raise IntegrityError."""
    if not db.in_transaction:
        raise RuntimeError("claim_action requires a write transaction")
    decision.verify_key()  # Nested JSON arguments can change after payload construction.
    db.execute(
        """INSERT INTO action_idempotency
           (idempotency_key, thread_id, action_name, policy_version_id, args_hash, status)
           VALUES (?, ?, ?, ?, ?, 'pending')""",
        (decision.idempotency_key, decision.thread_id, decision.action_name,
         decision.policy_version_id, digest(decision.args)),
    )


def complete_action(db: sqlite3.Connection, idempotency_key: str, receipt_json: str) -> None:
    receipt_json = json.dumps(json.loads(receipt_json), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    updated = db.execute(
        "UPDATE action_idempotency SET status='done', receipt_json=? WHERE idempotency_key = ? AND status='pending'",
        (receipt_json, idempotency_key),
    )
    if updated.rowcount != 1:
        raise ValueError("no pending action for this key")


def get_action(db: sqlite3.Connection, idempotency_key: str):
    return db.execute("SELECT status, receipt_json FROM action_idempotency WHERE idempotency_key = ?",
                      (idempotency_key,)).fetchone()
