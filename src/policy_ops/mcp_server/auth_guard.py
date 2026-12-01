import asyncio
import sqlite3
from collections.abc import Callable, Mapping
from time import monotonic

from pydantic import BaseModel, ConfigDict

from policy_ops.domain.models import Identifier


class AuthContext(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    tenant_id: Identifier
    user_id: Identifier
    role: Identifier


class ToolFailure(Exception):
    def __init__(self, code: str, detail: dict | None = None):
        super().__init__(code)
        self.code = code
        self.detail = detail


class AuthGuard:
    def __init__(self, grants: Mapping[tuple[str, str], frozenset[str]], timeout_s: float):
        self.grants = grants
        self.timeout_s = timeout_s

    async def run(self, actor: AuthContext | None, name: str, tenant_id: str,
                  execute: Callable[[float], dict]) -> dict:
        if actor is None:
            raise ToolFailure("unauthenticated")
        if name not in self.grants.get((actor.tenant_id, actor.role), ()):
            raise ToolFailure("forbidden")
        if tenant_id != actor.tenant_id:
            raise ToolFailure("scope_denied")
        deadline = monotonic() + self.timeout_s
        try:
            return await asyncio.wait_for(asyncio.to_thread(execute, deadline), self.timeout_s)
        except TimeoutError as exc:
            raise ToolFailure("timeout") from exc

    @staticmethod
    def require_owner(db: sqlite3.Connection, tenant_id: str, table: str, key: str, value: str):
        # Identifiers come exclusively from the server catalog.
        row = db.execute(f"SELECT 1 FROM {table} WHERE tenant_id=? AND {key}=?",
                         (tenant_id, value)).fetchone()
        if row is None:
            raise ToolFailure("scope_denied")
