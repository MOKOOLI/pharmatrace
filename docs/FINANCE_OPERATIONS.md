# Commercial finance operations

## Scope

PharmaTrace's finance module is an operational customer-credit and accounts-receivable (AR) subledger. It supports sales-risk decisions and collection visibility. It is **not** a statutory general ledger, tax engine, e-invoicing provider, bank reconciliation system, or payment gateway.

## Customer credit policy

Each customer can have one active credit profile per organization and currency:
- credit limit stored as integer minor currency units;
- payment terms in calendar days (0–365);
- explicit supported currency.

The credit-position endpoint reports open receivables plus the value of the customer's un-invoiced order pipeline. Sales-order approval checks existing receivables and already-approved open orders, then adds the order currently being approved. Draft orders are visible in the exposure report as pipeline but do not reserve approval capacity until approved. Once an order has an AR invoice, its order value is excluded from pipeline exposure to avoid double counting.

A configured customer currency must match the sales-order currency. If no credit profile exists, approval is not blocked by this module; organizations should configure credit terms before enabling credit control as a policy.

## Invoice lifecycle

An operational AR invoice can only be issued against a fully fulfilled sales order. The invoice:
- is unique per organization and sales order;
- snapshots ordered product, quantity, unit price, and line total;
- derives its due date from the customer's payment terms (defaults to same-day due date if no terms exist);
- tracks open, partially paid, and paid states.

Invoice numbers are organization-unique. The system does not generate legally compliant invoice numbering, VAT/tax calculations, mandatory jurisdictional fields, credit notes, or fiscal signatures. Those require jurisdiction-specific integration and review.

## Payments

A payment record is a manually recorded receipt with an external reference. It is allocated atomically to one invoice. The amount cannot exceed the invoice's outstanding balance. An organization-scoped idempotency key prevents duplicate receipt processing. The same key returns the original payment ID; it does not create a second receipt.

Bank settlement verification and matching against bank statements are outside this module. Users must not treat a manually entered reference as proof that funds cleared.

## Reporting

- Customer statement: invoice, paid and outstanding amounts, grouped totals by currency.
- Receivables aging: current, 1–30, 31–60, 61–90, and over-90-day buckets based on invoice due date and a caller-supplied ISO date or today's date.
- Credit position: limit, receivables, order pipeline, total exposure, and remaining headroom.

Amounts from different currencies are never added together. All money values are integers in minor units; clients must format them using the currency's exponent and locale.

## API

- `PUT /business/customers/{customer_id}/credit-terms`
- `GET /business/customers/{customer_id}/credit-position`
- `POST /business/invoices`
- `GET /business/invoices/{invoice_id}`
- `POST /business/payments`
- `GET /business/customers/{customer_id}/statement`
- `GET /business/finance/aging?as_of=YYYY-MM-DD`

All endpoints require an authenticated active organization membership and the corresponding finance, invoice, or payment permission. Organization scoping is enforced in the domain layer.

## Production gates

Before real financial operations are enabled:
1. Run the full CI matrix and add migration tests for existing databases.
2. Move from SQLite to PostgreSQL with managed schema migrations and backup/restore drills.
3. Add immutable correction workflows (credit notes, payment reversal/refund, write-off) rather than editing posted records.
4. Add maker-checker approval for credit-limit changes, invoice issuance, and payment posting.
5. Define invoice numbering, tax, e-invoice and retention rules for each operating jurisdiction.
6. Integrate bank statement reconciliation and ERP/accounting export with idempotent external references.
7. Complete security, finance-control, and customer acceptance reviews.

No statutory-accounting or regulatory-compliance claim is made by this module.
