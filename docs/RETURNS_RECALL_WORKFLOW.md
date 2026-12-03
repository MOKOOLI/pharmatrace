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

### Customer recall response evidence

The recall owner can record a response for each customer/batch pair that appears in its own fulfilment history:

- `acknowledged`: the customer contact confirms receipt of the recall communication; this is not proof of stock disposition.
- `unable_to_contact`: outreach has not produced a customer response.
- `no_stock`: the customer reports no remaining stock.
- `quarantined`: the customer reports remaining stock segregated from saleable inventory.
- `return_initiated`: the customer reports that return logistics have started.
- `reported_destroyed`: the customer reports destruction and supplies an evidence reference.

Every response is an append-only event with an organization-scoped idempotency key and an audit-ledger entry. The system validates that the customer received the recalled batch through a recorded fulfilment and that reported on-hand, return-initiated and destroyed quantities do not exceed recorded shipped units. Quarantined quantity is a subset of on-hand quantity.

The recall report exposes the latest response per customer/batch pair, the response history, pending pairs and response-recording coverage. Coverage is not a delivery receipt, independent verification, regulatory closure or proof that all affected units have been recovered. Quantity and destruction claims remain customer-reported; evidence references are traceability aids, not document validation.

The current workflow is entered by the recall-owning manufacturer/distributor. It does not provide an external customer portal, outbound email/SMS delivery, cross-tenant network recall exchange or authority notification. Those require separate partner identity, messaging and interoperability work.

## Important limitations
This increment does not yet include regulator/authority notification, customer acknowledgement, reverse logistics carrier tracking, destruction certificates, credit notes, refunds, returned-goods inspection checklists, or network-wide EPCIS event exchange. These are separate capabilities, not assumed by a recall report.
