# Returns, quarantine and recall traceability

## Operating model for a pharmaceutical company

### Customer returns
- A return must reference an order line and the exact batch that was dispatched to that customer.
- Returned quantity is capped at the quantity shipped from that batch, less all previously recorded return claims.
- The intake record captures the customer, order, batch, quantity and reason.
- Every intake starts as `pending_inspection`.
- Quality review can move it to `quarantined` or `rejected`.
- Returned units are deliberately **not added to saleable inventory** by this workflow. A separate controlled inspection, disposition and stock-adjustment process is required before any re-entry into stock.

### Batch recall
- A recall case identifies one or more tenant-owned batches, a reason and severity.
- Released batches are immediately moved to `recalled` in the same database transaction as the recall record.
- Quarantined batches remain quarantined, since they are already excluded from saleable stock.
- Recall reporting joins batch-level fulfilment records to customer accounts and sales orders, providing a downstream customer list for the tenant's own recorded distribution.

## Controls
- Organization membership and role permission are checked for every operation.
- Cross-tenant batch, order, customer and return references are rejected.
- Recall creation is atomic: an unknown batch prevents partial recall creation.
- Return quantities cannot exceed quantities actually shipped for the exact order line and batch.
- Recall and return decisions are written to the tamper-evident audit ledger.
- Return acceptance means quarantine only, not automatic quality release or saleable stock.
- Recall traceability is limited to distribution events recorded within this tenant. It is not yet a multi-company network-wide trace or regulatory notification.

## API

All endpoints require an authenticated bearer token and active organization membership.

- POST /business/recalls
- GET /business/recalls/{recall_id}
- POST /business/customer-returns
- POST /business/customer-returns/{return_id}/review
- GET /business/customer-returns/{return_id}

## Important limitations
This increment does not yet include regulator/authority notification, customer acknowledgement, reverse logistics carrier tracking, destruction certificates, credit notes, refunds, returned-goods inspection checklists, or network-wide EPCIS event exchange. These are separate capabilities, not assumed by a recall report.
