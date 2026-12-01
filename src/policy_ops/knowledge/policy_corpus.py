"""Versioned experimental clauses for local retail retrieval evaluation."""
TOPICS = [
    ("cancel", "Order cancellation", "Cancellation requires an order ID and a recorded reason.",
     "Both pending and processed orders qualify for cancellation.", "Only pending orders qualify. A processed order cannot be cancelled."),
    ("returns", "Return payment channel", "For a delivered item, confirm the order, items and refund destination.",
     "Refund only the original payment method.", "Refund the original payment method or an existing gift card."),
    ("exchange", "Exchange price difference", "An exchange requires an available variant of the same product.",
     "Waive a positive price difference below ten dollars.", "Charge the full positive price difference to the selected payment method."),
    ("address", "Shipping address change", "Verify the destination and order status before replacing a delivery address.",
     "Allow changes until dispatch, including processed orders.", "Only a pending order may change its shipping address."),
    ("payment", "Change payment method", "Replace the payment method of a pending order after checking the new instrument.",
     "Two instruments may split the charge.", "Use one replacement instrument covering the entire charge."),
    ("variant", "Modify product options", "A pending order may substitute available product variants.",
     "Allow repeated changes to size or color before dispatch.", "Collect all size and color changes in one request; no second modification."),
    ("balance", "Gift card balance exception", "Check available gift card balance before charging an exchange difference.",
     "A supervisor may authorize a negative balance.", "Insufficient balance blocks the charge even with supervisor approval."),
    ("opened", "High value opened returns", "For an opened item valued above 500 dollars, record the seal condition.",
     "Accept opened merchandise without inspection.", "Require inspection unless transit damage was documented on delivery."),
    ("freight", "Cross-region delivery surcharge", "For a destination across regions, quote freight and transit time.",
     "Apply a flat surcharge and promise two business days.", "Quote the destination zone rate and allow five business days."),
    ("transition", "Historical order transition", "Select the governing terms when a customer files after the policy cutover.",
     "Use the claim filing date for a transition dispute.", "Use the original order date for a transition dispute, including a claim filed after cutover."),
]


def install_clauses(db, tenant):
    for number, (code, title, shared, old, current) in enumerate(TOPICS, 1):
        for version, start, end, status, rule in [
            ("v1", "2023-01-01", "2023-12-31", "expired", old),
            ("v2", "2024-01-01", None, "active", current),
        ]:
            doc = f"retail.{code}.{version}"
            body = f"## {title}\n{number}. {shared} {rule}"
            db.execute("""INSERT INTO policy_docs VALUES (?,?,?,?,?,?,?)
                       ON CONFLICT(doc_id) DO NOTHING""",
                       (doc, "retail." + code, version, start, end, status, body))
            db.execute("INSERT INTO retail_policies VALUES (?,?) ON CONFLICT DO NOTHING", (tenant, doc))
