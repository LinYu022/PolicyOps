"""SQLite-backed preferences scoped to an identity and conversation."""
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
import json
from typing import Literal
from uuid import uuid4

from policy_ops.domain.tau_retail import compact
from policy_ops.mcp_server.biz_db import write_transaction


def utc_time(now=None) -> datetime:
    if now is None:
        return datetime.now(UTC)
    instant = datetime.fromisoformat(now) if isinstance(now, str) else now
    if instant.utcoffset() is None:
        raise ValueError("now must include a UTC offset")
    return instant.astimezone(UTC)


def utc_stamp(instant: datetime) -> str:
    return instant.isoformat(timespec="seconds").replace("+00:00", "Z")


def upsert_memory(db, *, user_id, session_id, scope: Literal["user", "session"], key, value,
                  ttl_seconds=None, now=None):
    if scope not in ("user", "session"):
        raise ValueError("invalid scope")
    instant = utc_time(now)
    expires = None if ttl_seconds is None else utc_stamp(instant + timedelta(seconds=ttl_seconds))
    with write_transaction(db):
        db.execute(
            """INSERT INTO memories(mem_id,user_id,session_id,scope,key,value_json,updated_at,expires_at)
               VALUES (?,?,?,?,?,?,?,?)
               ON CONFLICT(user_id,session_id,scope,key) DO UPDATE SET
                   value_json=excluded.value_json, updated_at=excluded.updated_at, expires_at=excluded.expires_at""",
            (uuid4().hex, user_id, "*" if scope == "user" else session_id, scope, key,
             compact(value), utc_stamp(instant), expires),
        )


def recall_memories(db, *, user_id, session_id, now=None):
    rows = db.execute(
        """SELECT scope,key,value_json FROM memories WHERE user_id=?
           AND ((scope='session' AND session_id=?) OR (scope='user' AND session_id='*'))
           AND (expires_at IS NULL OR expires_at > ?) ORDER BY key,scope DESC""",
        (user_id, session_id, utc_stamp(utc_time(now))),
    )
    preferences = {key: {"scope":scope, "key":key, "value":json.loads(raw)} for scope, key, raw in rows}
    return list(preferences.values())


def append_pre_reply_recall(messages, memories):
    if memories:
        payload = compact(memories).replace("<", "\\u003c")
        messages.append({"role":"user", "content":f"<system-reminder>{payload}</system-reminder>"})
    return messages


def purge_expired(db, now=None) -> int:
    # Heartbeat owns the outer transaction so its cleanup event commits with these deletions.
    with nullcontext() if db.in_transaction else write_transaction(db):
        return db.execute("DELETE FROM memories WHERE expires_at <= ?", (utc_stamp(utc_time(now)),)).rowcount
