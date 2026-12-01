import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from time import monotonic
from typing import Literal

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.types import CallToolResult, TextContent
from pydantic import BaseModel, Field, create_model
from typing_extensions import TypedDict

from policy_ops.domain.dataset_adapter import DatasetAdapter
from policy_ops.domain.tau_retail import TRANSITIONS, compact, execute_transition
from policy_ops.domain.models import Identifier, WriteDecision
from policy_ops.mcp_server.auth_guard import AuthContext, AuthGuard, ToolFailure
from policy_ops.mcp_server.biz_db import claim_action, complete_action, connect, get_action, initialize, write_transaction
from policy_ops.mcp_server.retail import READS, RetailDatasetAdapter


class Identities(BaseModel):
    stdio: AuthContext | None = None
    tokens: dict[Identifier, AuthContext] = Field(default_factory=dict)


class OrderArgs(TypedDict):
    tenant_id: Identifier
    order_id: Identifier


class OpenArgs(OrderArgs):
    ticket_id: Identifier
    subject: Identifier


class CloseArgs(TypedDict):
    tenant_id: Identifier
    ticket_id: Identifier


class RefundDecision(WriteDecision):
    action_name: Literal["refund_order"]
    args: OrderArgs


class OpenDecision(WriteDecision):
    action_name: Literal["open_ticket"]
    args: OpenArgs


class CloseDecision(WriteDecision):
    action_name: Literal["close_ticket"]
    args: CloseArgs


class CancelArgs(OrderArgs):
    reason: Literal["no longer needed", "ordered by mistake"]


class Address(TypedDict):
    address1: Identifier
    address2: str
    city: Identifier
    state: Identifier
    country: Identifier
    zip: Identifier


class OrderAddressArgs(OrderArgs, Address):
    pass


class UserAddressArgs(Address):
    tenant_id: Identifier
    user_id: Identifier


class PaymentArgs(OrderArgs):
    payment_method_id: Identifier


class ReturnArgs(PaymentArgs):
    item_ids: list[Identifier]


class ExchangeArgs(ReturnArgs):
    new_item_ids: list[Identifier]


RETAIL_WRITES = {
    name: create_model(name + "_decision", __base__=WriteDecision,
                       action_name=(Literal[name], ...), args=(arguments, ...))
    for name, arguments in {
        "cancel_order": CancelArgs, "modify_order_address": OrderAddressArgs,
        "return_order": ReturnArgs, "exchange_order": ExchangeArgs, "modify_order_items": ExchangeArgs,
        "modify_order_payment": PaymentArgs, "modify_user_address": UserAddressArgs,
    }.items()
}


WRITE_MODELS = {**RETAIL_WRITES, "refund_order": RefundDecision, "open_ticket": OpenDecision,
                "close_ticket": CloseDecision}
READ_TOOLS = frozenset(READS) - {"list_audit"}
ROLE_TOOLS = {
    "readonly_agent": READ_TOOLS,
    "support_agent": READ_TOOLS | {"open_ticket", "close_ticket"},
    "supervisor": frozenset(READS) | WRITE_MODELS.keys(),
}


def apply_action(db, actor, decision, precheck=None):
    args = decision.args
    tenant = actor.tenant_id
    if isinstance(decision, CloseDecision):
        table, key = "tickets", "ticket_id"
    elif decision.action_name == "modify_user_address":
        table, key = "users", "user_id"
    else:
        table, key = "orders", "order_id"
    AuthGuard.require_owner(db, tenant, table, key, args[key])
    AuthGuard.require_owner(db, tenant, "retail_policies", "doc_id", decision.policy_version_id)
    try:
        claim_action(db, decision)
    except sqlite3.IntegrityError as exc:
        if exc.sqlite_errorcode == sqlite3.SQLITE_CONSTRAINT_PRIMARYKEY:
            status, receipt = get_action(db, decision.idempotency_key)
            raise ToolFailure("duplicate_action", {"status": status, "receipt": json.loads(receipt) if receipt else None}) from exc
        raise

    if not db.execute("SELECT 1 FROM policy_docs WHERE doc_id=? AND status!='revoked'",
                      (decision.policy_version_id,)).fetchone():
        raise ToolFailure("invalid_policy")
    if precheck:
        precheck(db, decision)
    if decision.action_name in TRANSITIONS:
        try:
            receipt = execute_transition(db, tenant, decision.action_name,
                                         {k: v for k, v in args.items() if k != "tenant_id"})
        except ValueError as exc:
            raise ToolFailure("state_conflict", {"reason": str(exc)}) from exc
    elif isinstance(decision, RefundDecision):
        changed = db.execute("""UPDATE orders SET status='refunded'
            WHERE tenant_id=? AND order_id=? AND status='paid' RETURNING total_cents""",
            (tenant, args["order_id"])).fetchone()
        if changed is None:
            raise ToolFailure("state_conflict")
        db.execute("INSERT INTO refunds(tenant_id,order_id,amount_cents) VALUES (?,?,?)",
                   (tenant, args["order_id"], changed["total_cents"]))
        receipt = {"order_id": args["order_id"], "amount_cents": changed["total_cents"], "status": "refunded"}
    elif isinstance(decision, OpenDecision):
        inserted = db.execute("""INSERT INTO tickets(tenant_id,ticket_id,order_id,subject,status)
            VALUES (?,?,?,?,'open') ON CONFLICT(tenant_id,ticket_id) DO NOTHING""",
            (tenant, args["ticket_id"], args["order_id"], args["subject"]))
        if inserted.rowcount != 1:
            raise ToolFailure("state_conflict")
        receipt = {"ticket_id": args["ticket_id"], "status": "open"}
    else:
        updated = db.execute("""UPDATE tickets SET status='closed'
            WHERE tenant_id=? AND ticket_id=? AND status='open'""", (tenant, args["ticket_id"]))
        if updated.rowcount != 1:
            raise ToolFailure("state_conflict")
        receipt = {"ticket_id": args["ticket_id"], "status": "closed"}
    db.execute("""INSERT INTO action_audit(tenant_id,idempotency_key,user_id,action_name,policy_version_id)
                  VALUES (?,?,?,?,?)""", (tenant, decision.idempotency_key, actor.user_id,
                                          decision.action_name, decision.policy_version_id))
    complete_action(db, decision.idempotency_key, compact(receipt))
    return receipt


def create_server(path: Path, identities: Identities, *, transport: str, timeout_s: float = 5,
                  adapter: DatasetAdapter | None = None, precheck=None) -> MCPServer:
    with closing(connect(path)) as db:
        initialize(db, adapter if adapter is not None else RetailDatasetAdapter())
    server = MCPServer("PolicyOps")
    writes = WRITE_MODELS
    actors = list(identities.tokens.values())
    if identities.stdio:
        actors.append(identities.stdio)
    guard = AuthGuard({(a.tenant_id, a.role): ROLE_TOOLS.get(a.role, frozenset()) for a in actors}, timeout_s)

    async def dispatch(ctx, name, tenant_id, resource_id=None, decision=None):
        if transport == "stdio":
            actor = identities.stdio
        else:
            header = (ctx.headers or {}).get("authorization", "")
            scheme, _, token = header.partition(" ")
            actor = identities.tokens.get(token) if scheme.lower() == "bearer" else None

        def execute(deadline):
            def check_time():
                if monotonic() >= deadline:
                    raise ToolFailure("timeout")

            check_time()
            busy_timeout_ms = max(50, min(5000, int((deadline - monotonic()) * 1000)))
            with closing(connect(path, busy_timeout_ms)) as db:
                db.row_factory = sqlite3.Row
                if decision is not None:
                    with write_transaction(db):
                        check_time()  # A cancelled worker may have been waiting for BEGIN IMMEDIATE.
                        result = apply_action(db, actor, decision, precheck)
                        check_time()
                    return result
                query = READS[name]
                with db:
                    db.execute("BEGIN")
                    if query.owner_table:
                        guard.require_owner(db, tenant_id, query.owner_table, query.owner_key, resource_id)
                    return {"rows": query.rows(db, tenant_id, resource_id)}

        try:
            data = await guard.run(actor, name, tenant_id, execute)
            payload = {"ok": True, "data": data}
        except ToolFailure as exc:
            payload = {"ok": False, "error": {"code": exc.code, **(exc.detail or {})}}
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode != sqlite3.SQLITE_BUSY:
                raise
            payload = {"ok": False, "error": {"code": "timeout"}}
        return CallToolResult(content=[TextContent(type="text", text=json.dumps(payload, ensure_ascii=False))],
                              structured_content=payload, is_error=not payload["ok"])

    def read_handler(name, keyed):
        async def by_id(tenant_id: Identifier, resource_id: Identifier, ctx: Context) -> CallToolResult:
            return await dispatch(ctx, name, tenant_id, resource_id)

        async def listing(tenant_id: Identifier, ctx: Context) -> CallToolResult:
            return await dispatch(ctx, name, tenant_id)

        return by_id if keyed else listing

    def write_handler(name, schema):
        async def write(decision: schema, ctx: Context) -> CallToolResult:
            return await dispatch(ctx, name, decision.args["tenant_id"], decision=decision)
        return write

    for name, query in READS.items():
        description = f"Read {query.columns} for the authorized tenant."
        if query.owner_key:
            description += f" Pass {query.owner_key} as resource_id."
        server.add_tool(read_handler(name, query.owner_key), name=name, description=description)
    for name, schema in writes.items():
        server.add_tool(write_handler(name, schema), name=name, description={
            "refund_order": "Refund the full value of a paid order.",
            "open_ticket": "Open a support ticket for an order.",
            "close_ticket": "Close an open support ticket.",
        }.get(name, name.replace("_", " ").capitalize() + " for the specified retail record."))
    return server


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--transport", choices=["stdio", "streamable-http"], default="stdio")
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--identities", required=True, type=Path)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", default=8000, type=int)
    parser.add_argument("--timeout-s", default=5.0, type=float)
    opts = parser.parse_args()
    identities = Identities.model_validate_json(opts.identities.read_bytes())
    server = create_server(opts.db, identities, transport=opts.transport, timeout_s=opts.timeout_s)
    if opts.transport == "stdio":
        server.run("stdio")
    else:
        server.run("streamable-http", host=opts.host, port=opts.port, stateless_http=True)


if __name__ == "__main__":
    main()
