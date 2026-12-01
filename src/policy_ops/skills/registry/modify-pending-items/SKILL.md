---
name: modify-pending-items
description: Change size, color or other product options before fulfillment.
allowed_tools: [get_user_details, list_user_orders, get_order_details, get_product_details, modify_order_items]
policy_topics: [variant, size, color]
---

1. Verify owner and pending order. Inspect the purchased lines and available variants of the same products.
2. Validate every requested option and payment for the difference. Submit all item_ids and matching new_item_ids together with payment_method_id in one modify_order_items call.
3. Report the updated lines; exclude and explain any unrequested full refund or unsupported discount.
