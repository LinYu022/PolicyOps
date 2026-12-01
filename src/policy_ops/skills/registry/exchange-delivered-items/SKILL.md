---
name: exchange-delivered-items
description: Exchange delivered items for available variants and settle the difference.
allowed_tools: [get_user_details, list_user_orders, get_order_details, get_product_details, exchange_order]
policy_topics: [exchange, replacement, price difference]
---

1. Verify the customer, delivered order, affected item_ids and payment instrument. Inspect product variants for each affected product; match all requested options, availability and any price preference.
2. Pair each original item with its new_item_id in order, checking price difference and gift card funds where relevant. Submit exchange_order once with all pairs and payment_method_id.
3. Report the exchange receipt. Fulfil authorized, supported replacements and explain any separate price match, coupon or unrelated refund restriction.
