# Business Core: tenant-scoped inventory foundation

## Scope of this increment

This increment introduces the first commercial operating domain for PharmaTrace:
organizations, sites, warehouses, product catalog entries, batches, inventory
balances, inventory movements, FEFO dispatch and expiry-risk reporting.

It is a domain foundation with initial supplier and procurement workflows, not yet a production-ready customer-facing platform.
The identity layer now provides persisted users, invitation-based onboarding and
live membership validation. Inventory business methods remain internal until their
versioned API contracts and authorization rules are separately reviewed.

## Data ownership and tenant isolation

Every business record carries an `org_id`. Foreign keys include the organization
identifier so a warehouse, batch or product from another tenant cannot be attached
by guessing an identifier. Service methods additionally compare the authenticated
claim's organization with the requested organization and reject cross-tenant access.

The organization provisioning method is an internal trusted hook. It must not be
published as an unauthenticated route. The trusted provisioning CLI creates an organization and its first owner. Public
registration consumes a single-use invitation and never accepts a caller-selected
role or organization. See `docs/IDENTITY_SECURITY.md`.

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
| Inventory and expiry reports | `inventory`, `expiry_report` |\n| Supplier qualification and purchasing | `register_supplier`, `qualify_supplier`, `create_purchase_order`, `approve_purchase_order` |\n| Goods receipt into quarantine | `receive_purchase_order_line` |

## Important limitations before production

1. The legacy in-memory signup flow has been replaced on this branch with persisted
   invitation-based identity. The new flow still requires production email delivery,
   rate limiting, secret management and independent security review. Do not treat
   this PR as production authorization or regulatory certification.
2. The current storage engine is SQLite. It is suitable for local development and
   single-process pilots, not the intended multi-tenant production deployment.
   PostgreSQL, Alembic migrations, connection pooling and operational backups are next.
3. Authentication and invitation API routes are wired to the identity store. The
   inventory Business Core still has no public API routes or customer UI.
4. Reservation allocation, purchase orders, sales orders, returns, recall cases,
   cold-chain sensor ingestion and ERP/WMS integrations remain future modules.
5. The ledger is tamper-evident within the database. It does not prove that the
   original event was truthful, and external anchoring/backup is still required.
6. Product GTIN validation checks the check digit; it does not assert that a GTIN
   is licensed to or allocated to the customer organization.

## Next engineering gates

1. Complete PostgreSQL migration, Alembic versioning and concurrency tests.
2. Add invitation email delivery, rate limits, secret rotation and audit events for
   identity lifecycle operations.
3. Expose versioned inventory APIs only after tenant-isolation and authorization review.
4. Add purchase order / goods receipt matching, supplier and customer partners,
   returns, quarantine and recall case workflows.
5. Add standards adapters for GS1 EPCIS 2.0.1 and GS1 identifiers after validating
   the target market's implementation guide. The current internal schema is not an
   EPCIS conformance claim.
