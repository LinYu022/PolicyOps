---
name: cancel-pending-order
description: Cancel a pending purchase and reverse the original payment.
allowed_tools: [get_user_details, list_user_orders, get_order_details, cancel_order]
policy_topics: [order cancellation, cancel, refund]
---

1. Verify the customer and identify the order, retaining the # prefix. List the customer's orders if the ID is missing.
2. Read the order, verify ownership and pending status. Select the supported reason that matches the request (no longer needed or ordered by mistake).
3. Submit cancel_order with order_id and reason. If a price match is unavailable and cancellation was requested as the fallback, execute cancellation and report the refund from the receipt.
