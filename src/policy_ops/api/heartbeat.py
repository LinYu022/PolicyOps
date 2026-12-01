import asyncio
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from policy_ops.domain.tau_retail import compact
from policy_ops.knowledge.memory_store import purge_expired, utc_stamp, utc_time
from policy_ops.mcp_server.biz_db import connect, write_transaction


class HeartbeatRunner:
    def __init__(self, path: Path, *, interval_seconds: float = 60, high_value_cents: int = 100_000):
        if interval_seconds <= 0:
            raise ValueError("interval_seconds must be positive")
        self.path = path
        self.interval_seconds = interval_seconds
        self.high_value_cents = high_value_cents
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self.error_count = 0

    def run_once(self, now=None):
        instant = utc_time(now)
        stamp = utc_stamp(instant)
        with closing(connect(self.path)) as db, write_transaction(db):
            def emit(kind, payload):
                if kind == "heartbeat_alert":
                    previous = db.execute("""SELECT json_remove(payload_json,'$.inspected_at') FROM sse_events
                        WHERE thread_id='heartbeat' AND event_type=? AND json_extract(payload_json,'$.tenant_id')=?
                        AND json_extract(payload_json,'$.category')=?
                        AND coalesce(json_extract(payload_json,'$.ticket_id'),json_extract(payload_json,'$.order_id'))=?
                        ORDER BY event_id DESC LIMIT 1""",
                        (kind, payload["tenant_id"], payload["category"], payload.get("ticket_id",payload["order_id"]))).fetchone()
                    if previous and json.loads(previous[0]) == payload:
                        return
                db.execute("""INSERT INTO sse_events(thread_id,event_type,payload_json,created_at)
                              VALUES ('heartbeat',?,?,?)""",
                           (kind, compact({"inspected_at":stamp, **payload}), stamp))

            orders = db.execute("""SELECT tenant_id,order_id,total_cents FROM orders
                                   WHERE status='pending' AND total_cents>=? ORDER BY tenant_id,order_id""",
                                (self.high_value_cents,))
            for tenant, order, amount in orders:
                emit("heartbeat_alert", {"category":"high_value_pending_order", "tenant_id":tenant,
                                         "order_id":order, "total_cents":amount})
            tickets = db.execute("""SELECT tenant_id,ticket_id,order_id FROM tickets
                                    WHERE status='open' ORDER BY tenant_id,ticket_id""")
            for tenant, ticket, order in tickets:
                emit("heartbeat_alert", {"category":"open_ticket", "tenant_id":tenant,
                                         "ticket_id":ticket, "order_id":order})
            removed = purge_expired(db, instant)
            expired = db.execute("""UPDATE policy_docs SET status='expired' WHERE status='active'
                                    AND effective_to IS NOT NULL AND effective_to < ?""",
                                 (instant.date().isoformat(),)).rowcount
            emit("heartbeat_cleanup", {"memories_purged":removed, "policies_expired":expired})

    async def _loop(self):
        while not self._stop.is_set():
            try:
                await asyncio.to_thread(self.run_once)
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc).lower() and "busy" not in str(exc).lower():
                    raise
                self.error_count += 1
                print(f"Heartbeat database busy: {exc}", file=sys.stderr)
            try:
                await asyncio.wait_for(self._stop.wait(), self.interval_seconds)
            except TimeoutError:
                continue

    async def start(self):
        if self._task is None:
            self._stop.clear()
            self._task = asyncio.create_task(self._loop())

    async def stop(self):
        if self._task is not None:
            self._stop.set()
            try:
                await self._task
            finally:
                self._task = None
