---
name: modify-order-address
description: Update a pending shipment destination or the customer's profile address.
allowed_tools: [get_user_details, list_user_orders, get_order_details, modify_order_address, modify_user_address]
policy_topics: [address, destination, delivery]
---

1. Verify the customer's identity and whether the request concerns a specific shipment, the profile, or both. Confirm order ownership and pending status for a shipment.
2. Pass address1, address2, city, state, country and zip to the appropriate tool with the order_id or user_id. Change the profile only when separately requested.
3. Complete eligible changes and identify any processed shipment or unsupported coupon request separately.
