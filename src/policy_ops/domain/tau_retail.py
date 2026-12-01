"""SQLite projection of the pinned tau-bench retail records."""
import json
from decimal import Decimal
from pathlib import Path

from policy_ops.domain import tau_transitions as tau
from policy_ops.knowledge.policy_corpus import install_clauses
from policy_ops.mcp_server.retail import RetailDatasetAdapter

TENANT = "tau-retail"
TRANSITIONS = {
    "cancel_order": tau.cancel_pending_order,
    "modify_order_address": tau.modify_pending_order_address,
    "return_order": tau.return_delivered_order_items,
    "exchange_order": tau.exchange_delivered_order_items,
    "modify_order_items": tau.modify_pending_order_items,
    "modify_order_payment": tau.modify_pending_order_payment,
    "modify_user_address": tau.modify_user_address,
}
DETAILS = {"users": ("user_profiles", "user_id"), "products": ("product_details", "product_id"),
           "orders": ("order_details", "order_id")}


def compact(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def cents(price):
    return int(Decimal(str(price)) * 100)


def read_source(directory):
    return {name: json.loads((directory / f"{name}.json").read_bytes()) for name in DETAILS}


def order_total(order):
    return sum(cents(item["price"]) for item in order["items"])


class TauRetailAdapter:
    def __init__(self, directory: Path, *, include_clauses=True):
        self.directory = directory
        self.include_clauses = include_clauses

    def initialize(self, db):
        RetailDatasetAdapter().initialize(db)
        if self.include_clauses:
            install_clauses(db, TENANT)
        if db.execute("SELECT 1 FROM user_profiles WHERE tenant_id=? LIMIT 1", (TENANT,)).fetchone():
            return
        self.import_records(db, read_source(self.directory))
        self.import_policies(db)

    def import_policies(self, db):
        wiki = (self.directory / "wiki.md").read_text(encoding="utf-8")
        old = wiki.replace("An order can only be cancelled if its status is 'pending'",
                           "An order can be cancelled if its status is 'pending' or 'processed'").replace(
            "or an existing gift card", "only; gift cards cannot be substituted")
        for version, start, end, status, body in [
            ("v1", "2023-01-01", "2023-12-31", "expired", old),
            ("v2", "2024-01-01", None, "active", wiki),
        ]:
            doc = "retail." + version
            db.execute("INSERT INTO policy_docs VALUES (?,?,?,?,?,?,?)",
                       (doc, "retail", version, start, end, status, body))
            db.execute("INSERT INTO retail_policies VALUES (?,?)", (TENANT, doc))

    @staticmethod
    def import_records(db, records):
        for key, user in records["users"].items():
            db.execute("INSERT INTO users VALUES (?,?,?,0)", (TENANT, key, " ".join(
                user["name"][field] for field in ("first_name", "last_name"))))
        for key, product in records["products"].items():
            price = min(cents(item["price"]) for item in product["variants"].values())
            db.execute("INSERT INTO products VALUES (?,?,?,?)", (TENANT, key, product["name"], price))
        for key, order in records["orders"].items():
            db.execute("INSERT INTO orders VALUES (?,?,?,?,?)",
                       (TENANT, key, order["user_id"], order_total(order), order["status"]))
            tracking = [number for f in order["fulfillments"] for number in f["tracking_id"]]
            if tracking:
                db.execute("INSERT INTO shipments VALUES (?,?,?,?)",
                           (TENANT, key, ",".join(tracking), "tracked"))
        for name, (table, _) in DETAILS.items():
            db.executemany(f"INSERT INTO {table} VALUES (?,?,?)",
                           ((TENANT, key, compact(row)) for key, row in records[name].items()))


def preview_transition(db, tenant, name, args):
    """Apply upstream rules to in-memory copies of the affected retail records."""
    def record(group, key):
        table, column = DETAILS[group]
        row = db.execute(f"SELECT record_json FROM {table} WHERE tenant_id=? AND {column}=?",
                         (tenant, key)).fetchone()
        if row is None:
            raise ValueError("missing retail record")
        return json.loads(row[0])

    data = {"orders": {}, "products": {}, "users": {}}
    if "order_id" in args:
        oid = args["order_id"]
        order = record("orders", oid)
        data["orders"][oid] = order
        uid = order["user_id"]
        for pid in {i["product_id"] for i in order["items"]}:
            data["products"][pid] = record("products", pid)
    else:
        uid = args["user_id"]
    data["users"][uid] = record("users", uid)
    result = TRANSITIONS[name](data, **args)
    if result.startswith("Error:"):
        raise ValueError(result)
    return uid, data


def execute_transition(db, tenant, name, args):
    uid, data = preview_transition(db, tenant, name, args)
    db.execute("UPDATE user_profiles SET record_json=? WHERE tenant_id=? AND user_id=?",
               (compact(data["users"][uid]), tenant, uid))
    if "order_id" in args:
        oid = args["order_id"]
        order = data["orders"][oid]
        db.execute("UPDATE order_details SET record_json=? WHERE tenant_id=? AND order_id=?",
                   (compact(order), tenant, oid))
        db.execute("UPDATE orders SET status=?,total_cents=? WHERE tenant_id=? AND order_id=?",
                   (order["status"], order_total(order), tenant, oid))
        return {"order_id": oid, "status": order["status"]}
    return {"user_id": uid, "address": data["users"][uid]["address"]}
