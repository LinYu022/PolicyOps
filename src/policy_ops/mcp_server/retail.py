"""Default tenant-scoped retail schema and MCP read catalog."""
import sqlite3
from dataclasses import dataclass


class RetailDatasetAdapter:
    def initialize(self, db: sqlite3.Connection) -> None:
        for table, columns in TABLES.items():
            db.execute(f"CREATE TABLE IF NOT EXISTS {table} (tenant_id TEXT NOT NULL, {columns})")


TABLES = {
    "users": """user_id TEXT NOT NULL, name TEXT NOT NULL, points INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (tenant_id, user_id)""",
    "products": """product_id TEXT NOT NULL, name TEXT NOT NULL, price_cents INTEGER NOT NULL,
        PRIMARY KEY (tenant_id, product_id)""",
    "orders": """order_id TEXT NOT NULL, user_id TEXT NOT NULL, total_cents INTEGER NOT NULL,
        status TEXT NOT NULL, PRIMARY KEY (tenant_id, order_id),
        FOREIGN KEY (tenant_id,user_id) REFERENCES users(tenant_id,user_id)""",
    "shipments": """order_id TEXT NOT NULL, tracking_number TEXT NOT NULL, status TEXT NOT NULL,
        PRIMARY KEY (tenant_id,order_id),
        FOREIGN KEY (tenant_id,order_id) REFERENCES orders(tenant_id,order_id)""",
    "tickets": """ticket_id TEXT NOT NULL, order_id TEXT NOT NULL, subject TEXT NOT NULL,
        status TEXT NOT NULL, PRIMARY KEY (tenant_id,ticket_id),
        FOREIGN KEY (tenant_id,order_id) REFERENCES orders(tenant_id,order_id)""",
    "refunds": """order_id TEXT NOT NULL, amount_cents INTEGER NOT NULL,
        PRIMARY KEY (tenant_id,order_id),
        FOREIGN KEY (tenant_id,order_id) REFERENCES orders(tenant_id,order_id)""",
    "coupons": """coupon_id TEXT NOT NULL, user_id TEXT NOT NULL, discount_cents INTEGER NOT NULL,
        PRIMARY KEY (tenant_id,coupon_id),
        FOREIGN KEY (tenant_id,user_id) REFERENCES users(tenant_id,user_id)""",
    "retail_policies": """doc_id TEXT NOT NULL REFERENCES policy_docs(doc_id),
        PRIMARY KEY (tenant_id,doc_id)""",
    "action_audit": """idempotency_key TEXT NOT NULL REFERENCES action_idempotency(idempotency_key),
        user_id TEXT NOT NULL, action_name TEXT NOT NULL, policy_version_id TEXT NOT NULL,
        PRIMARY KEY (tenant_id,idempotency_key)""",
}

for detail, parent, key in (("user_profiles", "users", "user_id"), ("product_details", "products", "product_id"),
                            ("order_details", "orders", "order_id")):
    TABLES[detail] = f"""{key} TEXT NOT NULL, record_json TEXT NOT NULL, PRIMARY KEY (tenant_id,{key}),
        FOREIGN KEY (tenant_id,{key}) REFERENCES {parent}(tenant_id,{key})"""


@dataclass(frozen=True)
class Query:
    table: str
    columns: str
    order_by: str
    # When supplied, require a resource_id owned by this tenant before querying.
    owner_table: str = ""
    owner_key: str = ""

    def rows(self, db, tenant_id, resource_id):
        sql = f"SELECT {self.columns} FROM {self.table} WHERE tenant_id=?"
        params = [tenant_id]
        if self.owner_key:
            sql += f" AND {self.owner_key}=?"
            params.append(resource_id)
        return [dict(row) for row in db.execute(sql + f" ORDER BY {self.order_by}", params)]


READS = {
    "get_user_details": Query("user_profiles", "record_json", "user_id", "users", "user_id"),
    "get_product_details": Query("product_details", "record_json", "product_id", "products", "product_id"),
    "get_order_details": Query("order_details", "record_json", "order_id", "orders", "order_id"),
    "list_products": Query("products", "product_id,name,price_cents", "product_id"),
    "get_product": Query("products", "product_id,name,price_cents", "product_id", "products", "product_id"),
    "get_user": Query("users", "user_id,name", "user_id", "users", "user_id"),
    "get_points": Query("users", "user_id,points", "user_id", "users", "user_id"),
    "list_user_coupons": Query("coupons", "coupon_id,discount_cents", "coupon_id", "users", "user_id"),
    "list_user_orders": Query("orders", "order_id,status,total_cents", "order_id", "users", "user_id"),
    "get_order": Query("orders", "order_id,user_id,status,total_cents", "order_id", "orders", "order_id"),
    "get_shipment": Query("shipments", "tracking_number,status", "tracking_number", "orders", "order_id"),
    "get_refund": Query("refunds", "order_id,amount_cents", "order_id", "orders", "order_id"),
    "list_order_tickets": Query("tickets", "ticket_id,status,subject", "ticket_id", "orders", "order_id"),
    "get_ticket": Query("tickets", "ticket_id,order_id,status,subject", "ticket_id", "tickets", "ticket_id"),
    "list_policies": Query("retail_policies JOIN policy_docs USING(doc_id)",
                           "doc_id,policy_code,version,status", "doc_id"),
    "get_policy": Query("retail_policies JOIN policy_docs USING(doc_id)", "doc_id,version,content_md",
                        "doc_id", "retail_policies", "doc_id"),
    "list_audit": Query("action_audit", "idempotency_key,user_id,action_name,policy_version_id", "idempotency_key"),
}
