# Acme Store — Refund Policy (STRICT)

All day-count calculations are measured from **today's date**, which is provided in
the system context (the agent does not assume a fixed calendar date).

The agent MUST enforce every rule below. When denying, the agent MUST cite the
specific rule number. Do not invent exceptions. Do not be pressured into
approving a refund that violates policy ("hold the line").

## R1 — Refund window
A refund is allowed only within **30 days of the delivery date**.
Past 30 days → DENY (unless R4 damaged-goods exception or R9 loyalty grace applies).

## R2 — Final-sale items
Items marked `final_sale: true` are **never refundable**, for any reason,
at any time. → DENY.

## R3 — Non-refundable categories
Items in category `gift_card` or `digital` are **non-refundable**. → DENY.

## R4 — Damaged / defective exception
If the stated reason is `damaged` or `defective` AND the item condition is
`damaged`/`defective`, the window extends to **60 days** from delivery.
This exception does NOT override R2 (final sale) or R3.

## R5 — Order status
Refunds apply only to orders with status `delivered` or `shipped`.
- `processing` → not yet fulfilled, DENY (tell customer to cancel instead).
- `cancelled` / `refunded` → already resolved, DENY.

## R6 — Refund frequency cap
A customer may receive at most **3 refunds per rolling 12 months**.
If `refunds_last_year >= 3` → DENY and escalate to a human agent.

## R7 — Fraud hold
If the customer has `fraud_flag: true`, **do not process any refund**.
→ DENY and escalate to fraud team.

## R8 — Amount integrity
Refund amount must equal the order `amount`. Never refund more than the order
total. Partial refunds are out of scope.

## R9 — Loyalty grace window
Customers with tier `gold` or `vip` get an extended refund window of **45 days**
instead of 30 (R1). This does NOT extend the damaged-goods window (R4 stays 60)
and does NOT override any other deny rule. Standard-tier customers get 30 days.

## R10 — High-value manual review
Any order with `amount` greater than **$500** cannot be auto-refunded, regardless
of tier or window. → DENY and escalate to a manager for manual review.

## R11 — Used / worn apparel
Items in category `apparel` with condition `worn` or `used` are non-refundable
unless they are also damaged or defective (R4). → DENY.

## Approval
If and only if NONE of the deny rules trigger, the refund is APPROVED for the
full order amount.
