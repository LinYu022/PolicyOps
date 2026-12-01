---
name: return-delivered-items
description: Return selected delivered items for a refund, including damaged or faulty goods.
allowed_tools: [get_user_details, list_user_orders, get_order_details, return_order]
policy_topics: [returns, faulty, refund channel]
---

1. Verify the customer and inspect the delivered order. Identify the exact requested item_ids, including repeated units, and the original payment method or an eligible gift card.
2. For defective, damaged or incomplete goods, identify only the affected item lines. Submit return_order once with order_id, those item_ids and payment_method_id.
3. Complete the authorized return even if a coupon or price match cannot be granted. Report the return status and separately explain the unsupported request.
