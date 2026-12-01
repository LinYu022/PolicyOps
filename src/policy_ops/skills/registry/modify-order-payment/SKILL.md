---
name: modify-order-payment
description: Replace the payment instrument on a pending order.
allowed_tools: [get_user_details, list_user_orders, get_order_details, modify_order_payment]
policy_topics: [payment method, balance]
---

1. Match customer and pending order. Check the original payment and requested replacement against the customer's saved instruments.
2. Require a different single instrument with enough funds if it is a gift card. Submit order_id and payment_method_id to modify_order_payment.
3. Report the change and applicable reversal; explain unsupported split payments or price matches separately.
