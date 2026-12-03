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

Business management endpoints require an authenticated bearer token and active organization membership. The two customer portal endpoints instead require a scoped, expiring portal credential in the JSON request body.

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

### Scoped customer recall portal

A recall owner with recall:manage can create a short-lived access credential for exactly one recorded customer/batch pair. The API returns a relative portal_path such as `/portal/recalls#token=...`; combine it with the deployed public origin before securely delivering it:

- GET /portal/recalls serves the bilingual customer interface.
- POST /business/recalls/{recall_id}/portal-links creates a random credential valid for 5 minutes to 7 days (default 72 hours).
- POST /portal/recalls/access accepts the credential in the request body and returns only the named recall, product, lot, expiry, customer label and that customer's recorded shipped quantity for the scoped batch.
- POST /portal/recalls/respond lets the holder submit one of the existing recall response states. The response is recorded in the same append-only response history and audit ledger.
- POST /business/recall-portal-links/{link_id}/revoke revokes a link. Issuing a replacement link for the same recall/customer/batch automatically revokes the previous active link.

Only a SHA-256 hash of the bearer credential is stored. The credential is returned once at creation and must be treated like a password; do not put it in analytics, application logs, support tickets or public issue trackers. The link does not grant an organization login, list other customers, expose other batches, or permit access to invoices, orders or inventory.

Portal submissions are attributed in the audit ledger to a portal-link identity, not to a verified natural person. They are customer-reported statements and are not proof of delivery, physical quarantine, destruction or independent verification.

**Delivery boundary:** link creation currently returns delivery_status=not_sent. No email/SMS provider is configured or invoked by this API increment. An operator must securely deliver the credential using an approved channel; automated notification, bounce handling, recipient verification, rate limiting, and external customer identity proofing remain separate production requirements.

## Important limitations
This increment does not yet include regulator/authority notification, customer acknowledgement, reverse logistics carrier tracking, destruction certificates, credit notes, refunds, returned-goods inspection checklists, or network-wide EPCIS event exchange. These are separate capabilities, not assumed by a recall report.
