from collections import Counter
from contextlib import closing
from datetime import UTC, datetime
import json
from pathlib import Path
import sqlite3

from pydantic import ValidationError

from policy_ops.domain.tau_retail import TRANSITIONS, preview_transition
from policy_ops.mcp_server.auth_guard import ToolFailure
from policy_ops.mcp_server.server import ROLE_TOOLS, WRITE_MODELS


def validate_write_precheck(db, pending, actor, as_of_date=None):
    model = WRITE_MODELS.get(pending.get("action_name"))
    if model is None:
        raise ToolFailure("invalid_arguments")
    try:
        decision = model.model_validate(pending)
    except ValidationError as exc:
        raise ToolFailure("invalid_arguments") from exc
    name, args = decision.action_name, decision.args
    tenant = args["tenant_id"]
    if tenant != actor.tenant_id:
        raise ToolFailure("scope_denied")
    if name not in ROLE_TOOLS.get(actor.role, ()):
        raise ToolFailure("forbidden")
    row = db.execute("""SELECT status,effective_from,effective_to FROM policy_docs JOIN retail_policies USING(doc_id)
                        WHERE doc_id=? AND tenant_id=?""", (decision.policy_version_id,tenant)).fetchone()
    if row is None or row[0] == "revoked":
        raise ToolFailure("invalid_policy")
    day = as_of_date or datetime.now(UTC).date().isoformat()
    status, start, end = row
    if day < start or (end and day > end) or (not as_of_date and status != "active"):
        raise ToolFailure("expired_policy")
    if name == "close_ticket":
        record = db.execute("SELECT status FROM tickets WHERE tenant_id=? AND ticket_id=?", (tenant,args["ticket_id"])).fetchone()
        valid = record is not None and record[0] == "open"
    elif name == "modify_user_address":
        valid = True  # preview_transition loads the tenant's user profile.
    else:
        record = db.execute("SELECT status FROM orders WHERE tenant_id=? AND order_id=?", (tenant,args["order_id"])).fetchone()
        required = {"refund_order":"paid","return_order":"delivered","exchange_order":"delivered"}.get(name,"pending")
        valid = record is not None and (name == "open_ticket" or record[0] == required)
        if valid and name == "open_ticket":
            valid = not db.execute("SELECT 1 FROM tickets WHERE tenant_id=? AND ticket_id=?", (tenant,args["ticket_id"])).fetchone()
    if not valid:
        raise ToolFailure("policy_precondition_failed")
    if name in TRANSITIONS:
        try:
            preview_transition(db,tenant,name,{k:v for k,v in args.items() if k != "tenant_id"})
        except ValueError as exc:
            raise ToolFailure("policy_precondition_failed") from exc
    return decision


def require(condition, message):
    if not condition:
        raise RuntimeError("post-write invariant failed: " + message)


def assert_post_write_invariants(path, decision, receipt):
    a = decision.args
    tenant, name, key = a["tenant_id"], decision.action_name, decision.idempotency_key
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        rows = db.execute("SELECT status,receipt_json FROM action_idempotency WHERE idempotency_key=?", (key,)).fetchall()
        require(len(rows)==1 and rows[0][0]=="done" and rows[0][1] and receipt and json.loads(rows[0][1])==receipt, "receipt")
        count, = db.execute("""SELECT count(*) FROM action_audit WHERE tenant_id=? AND idempotency_key=?
                               AND action_name=? AND policy_version_id=?""",(tenant,key,name,decision.policy_version_id)).fetchone()
        require(count==1,"audit")
        if name in ("open_ticket","close_ticket"):
            row = db.execute("SELECT status,order_id,subject FROM tickets WHERE tenant_id=? AND ticket_id=?",
                             (tenant,a["ticket_id"])).fetchone()
            require(row is not None and (row==("open",a["order_id"],a["subject"]) if name=="open_ticket"
                                         else row[0]=="closed"), "ticket")
        elif name == "modify_user_address":
            row = db.execute("SELECT record_json FROM user_profiles WHERE tenant_id=? AND user_id=?",(tenant,a["user_id"])).fetchone()
            require(row and json.loads(row[0])["address"] == address(a),"user address")
        else:
            ids = (tenant,a["order_id"])
            row = db.execute("SELECT status,total_cents FROM orders WHERE tenant_id=? AND order_id=?",ids).fetchone()
            expected = {"refund_order":"refunded","cancel_order":"cancelled","return_order":"return requested",
                        "exchange_order":"exchange requested","modify_order_items":"pending (item modified)",
                        "modify_order_address":"pending","modify_order_payment":"pending"}[name]
            require(row and row[0]==expected,"order status")
            if name=="refund_order":
                require(db.execute("SELECT amount_cents FROM refunds WHERE tenant_id=? AND order_id=?",ids).fetchall()==[(row[1],)],"refund")
            else:
                raw = db.execute("SELECT record_json FROM order_details WHERE tenant_id=? AND order_id=?",ids).fetchone()
                require(raw is not None,"order details")
                order = json.loads(raw[0])
                require(order["status"]==expected,"detail status")
                if name=="modify_order_address":
                    require(order["address"]==address(a),"order address")
                elif name=="modify_order_payment":
                    require(order["payment_history"][-2]["payment_method_id"]==a["payment_method_id"],"payment")
                elif name=="modify_order_items":
                    require(not (Counter(a["new_item_ids"])-Counter(i["item_id"] for i in order["items"])), "variants")
                elif name=="cancel_order":
                    require(order["cancel_reason"]==a["reason"],"cancellation reason")
                else:
                    prefix = "exchange" if name=="exchange_order" else "return"
                    require(order[prefix+"_items"]==sorted(a["item_ids"]) and
                            order[prefix+"_payment_method_id"]==a["payment_method_id"],"requested items and payment")
                    if prefix=="exchange":
                        require(order["exchange_new_items"]==sorted(a["new_item_ids"]),"replacement items")
    return True


def address(args):
    return {k:args[k] for k in ("address1","address2","city","state","country","zip")}
