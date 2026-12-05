# Sales and distribution workflow

## Commercial workflow for pharmaceutical companies

1. Register customer accounts such as wholesalers, pharmacies, hospitals, clinics and retailers.
2. Create draft sales orders with product quantities, currency and agreed unit prices.
3. Require a second user to approve the order; the creator cannot approve their own order.
4. Fulfil an approved order from a selected warehouse. Allocation uses FEFO (earliest expiry first) and only considers released, non-expired stock that is not already reserved.
5. Record batch-level allocations and inventory dispatch movements atomically. The order becomes partially fulfilled or fulfilled according to the outstanding quantities.

## Business controls

- Customer, order and line records are scoped to the authenticated organization.
- Cross-organization customer and product references are rejected.
- Fulfilment cannot exceed ordered quantities.
- Insufficient available stock aborts the entire fulfilment transaction.
- Quarantined, blocked, recalled and expired batches are excluded from allocation.
- Repeating the same fulfilment idempotency key returns the original fulfilment without a second dispatch.
- Each dispatch movement and the overall fulfilment event are recorded in the tamper-evident ledger.
- Prices are integer minor currency units. A fulfilled order is not an invoice, tax calculation, payment or accounts-receivable posting.

## API

All endpoints require a bearer token and active organization membership.

- POST /business/customers
- POST /business/sales-orders
- POST /business/sales-orders/{order_id}/approve
- POST /business/sales-orders/{order_id}/fulfill
- GET /business/sales-orders/{order_id}

## Not yet included

Credit limits, receivables, invoice issuance, VAT/tax, discounts, rebates, sales commissions, cold-chain proof of delivery, returns and recalls remain separate workflows.
