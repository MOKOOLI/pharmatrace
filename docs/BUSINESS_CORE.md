# Business Core: tenant-scoped inventory foundation

## Scope of this increment

This increment introduces the first commercial operating domain for PharmaTrace:
organizations, sites, warehouses, product catalog entries, batches, inventory
balances, inventory movements, FEFO dispatch and expiry-risk reporting.

It is a domain foundation, not yet a production-ready customer-facing workflow.
The new service is intentionally not exposed through public API routes until the
identity, organization provisioning and membership model is hardened.

## Data ownership and tenant isolation

Every business record carries an `org_id`. Foreign keys include the organization
identifier so a warehouse, batch or product from another tenant cannot be attached
by guessing an identifier. Service methods additionally compare the authenticated
claim's organization with the requested organization and reject cross-tenant access.

The organization provisioning method is an internal trusted hook. It must not be
published as an unauthenticated route. A future onboarding flow must create an
organization and its first owner atomically, verify the email/domain or invitation,
and then issue scoped memberships.

## Inventory semantics

- Quantities are integer saleable units; fractional quantities are rejected.
- A batch must be in `released` status before stock can be received or dispatched.
- Expired stock cannot be dispatched.
- Recalled, blocked or quarantined batches are excluded from FEFO selection.
- Dispatch cannot consume reserved quantities.
- FEFO sorts eligible batches by expiry date, then batch ID for deterministic tie-breaking.
- FEFO plans and posts all movement rows in a single database transaction.
- Each write has an organization-scoped idempotency key. Retrying the same receipt,
  dispatch or adjustment returns the original movement rather than posting twice.
- Inventory movements, balance updates and the tamper-evident audit event are committed
  together; any failure rolls back the complete operation.

## Current capabilities

| Capability | Service method |
|---|---|
| Provision organization (trusted internal operation) | `provision_organization` |
| Create site and warehouse | `create_site`, `create_warehouse` |
| Register tenant product | `register_product` |
| Create and change batch status | `create_batch`, `set_batch_status` |
| Receive / dispatch / adjust stock | `receive_stock`, `dispatch_stock`, `adjust_stock` |
| FEFO dispatch across batches | `dispatch_fefo` |
| Inventory and expiry reports | `inventory`, `expiry_report` |

## Important limitations before production

1. The existing public signup flow still uses an in-memory user dictionary and allows
   callers to request non-regulator roles and an arbitrary organization ID. This is a
   critical onboarding/tenant-isolation blocker; do not expose this business service
   to external customers until signup is replaced with controlled organization
   provisioning, persisted users, verified membership and revocation.
2. The current storage engine is SQLite. It is suitable for local development and
   single-process pilots, not the intended multi-tenant production deployment.
   PostgreSQL, Alembic migrations, connection pooling and operational backups are next.
3. No customer-facing API routes or UI have been added in this increment.
4. Reservation allocation, purchase orders, sales orders, returns, recall cases,
   cold-chain sensor ingestion and ERP/WMS integrations remain future modules.
5. The ledger is tamper-evident within the database. It does not prove that the
   original event was truthful, and external anchoring/backup is still required.
6. Product GTIN validation checks the check digit; it does not assert that a GTIN
   is licensed to or allocated to the customer organization.

## Next engineering gates

1. Replace demo authentication with persisted users, organizations, invitations and
   membership-scoped roles; revoke existing sessions on membership changes.
2. Move the schema to PostgreSQL with versioned migrations and test concurrency.
3. Expose a versioned API only after tenant isolation and auth tests pass.
4. Add purchase order / goods receipt matching, supplier and customer partners,
   returns, quarantine and recall case workflows.
5. Add standards adapters for GS1 EPCIS 2.0.1 and GS1 identifiers after validating
   the target market's implementation guide. The current internal schema is not an
   EPCIS conformance claim.
