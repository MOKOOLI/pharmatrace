# Procurement and supplier operations

## Commercial workflow

The first procurement increment models the operational hand-off between purchasing,
supplier qualification, warehouse receiving and quality release.

1. Register a supplier in the tenant. New suppliers start as `pending`.
2. A regulator-scoped quality identity qualifies the supplier as approved, suspended
   or rejected. A tenant cannot approve its own supplier record through the
   procurement role.
3. Create a purchase order with one or more product lines, ordered quantities and
   unit prices in minor currency units (for example cents).
4. A different user approves the draft purchase order. The creator cannot approve
   their own order.
5. Receive each line into a warehouse against a lot and expiry. The receiving
   operation creates a batch in `quarantine`, records a goods receipt and updates
   the outstanding quantity atomically.
6. A separate quality release is required before the quarantined batch can enter
   saleable inventory. Only then can the normal inventory receipt workflow post
   on-hand stock.

## Controls

- Supplier, purchase order, line and goods receipt records are tenant-scoped with
  composite foreign keys.
- Only approved suppliers can be used on new purchase orders.
- Purchase order quantities cannot be over-received.
- Receipt idempotency keys prevent duplicate receiving when clients retry.
- Existing batch IDs must match the product, lot and expiry supplied at receiving.
- Receiving does not silently add saleable inventory; batches remain quarantined.
- Every supplier, qualification, purchase-order, approval, batch-creation and goods
  receipt event is written to the tamper-evident ledger in the same transaction.
- Purchase order approval uses a two-person rule: the creator cannot approve the
  same order.

## API

All endpoints require a bearer token with an active tenant membership.

- `POST /business/suppliers`
- `POST /business/suppliers/{supplier_id}/qualification` (regulator-scoped)
- `POST /business/purchase-orders`
- `POST /business/purchase-orders/{order_id}/approve`
- `POST /business/purchase-orders/{order_id}/lines/{line_id}/receipts`
- `GET /business/purchase-orders/{order_id}`

## Accounting boundary

Prices are stored as integer minor currency units to avoid floating-point rounding.
This increment does not yet create payable invoices, tax calculations, payment
transactions, supplier bank details or general-ledger postings. Those require
separate accounting requirements and jurisdiction-specific review.
