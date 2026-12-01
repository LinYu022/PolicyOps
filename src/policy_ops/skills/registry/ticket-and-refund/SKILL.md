---
name: ticket-and-refund
description: Open or close support tickets and process an authorized full refund on a paid order.
allowed_tools: [get_user_details, get_order, get_order_details, get_refund, list_order_tickets, open_ticket, close_ticket, refund_order]
policy_topics: [ticket, support, paid order refund]
---

1. Match the customer to the order. Inspect its status, refund history and existing tickets before writing.
2. Open a ticket with ticket_id, order_id and subject, or close the identified open ticket. For an explicitly authorized full refund, require paid status and check for an existing refund before calling refund_order.
3. Never expand a single-item return to a full refund. Use the delivered-item return skill when appropriate. Complete eligible ticket work and explain separate unsupported concessions.
