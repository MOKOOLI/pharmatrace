# Commercial finance: customer credit, receivables and collections

## Scope

This module is an operational customer-credit and accounts-receivable subledger for pharmaceutical manufacturers, distributors and pharmacies. It is not a statutory general ledger, tax engine, bank integration or legally compliant invoice issuer.

## Customer credit policy

- Configure a per-customer credit limit in integer minor currency units.
- Configure payment terms from 0 to 365 days and one supported currency.
- Credit exposure combines outstanding receivables with open sales orders and fulfilled-but-not-yet-invoiced orders.
- Sales order approval is blocked when exposure would exceed the configured limit or the order currency differs from the customer's credit currency.
- Customers without configured credit terms retain the existing order workflow; no implicit credit limit is invented.
- Lowering a limit below current exposure is allowed but reported as over-limit, so finance can manage existing exposure without rewriting history.

## Invoicing and payment recording

- An operational receivable invoice can only be issued for a fully fulfilled sales order.
- One invoice per sales order is enforced.
- Invoice lines snapshot product, quantity, unit price and line total.
- Payment receipts are allocated to one invoice, in the invoice currency.
- Partial payments update the remaining balance; overpayment is rejected.
- Payment idempotency keys are bound to the original invoice, amount and reference; reuse with a different payload is rejected.
- All money values are integer minor units. No floating-point arithmetic is used.

## Finance reporting

- Customer statement aggregates invoices, payments and outstanding balances by currency.
- Receivables aging groups outstanding balances into current, 1–30, 31–60, 61–90 and over-90-day buckets.
- Customer credit position shows credit limit, open order value, receivables, total exposure and remaining headroom.

## API

All endpoints require an authenticated bearer token and organization-scoped finance permission.

- PUT /business/customers/{customer_id}/credit-terms
- GET /business/customers/{customer_id}/credit-position
- POST /business/invoices
- GET /business/invoices/{invoice_id}
- POST /business/payments
- GET /business/customers/{customer_id}/statement
- GET /business/finance/aging

## Production and legal boundaries

- Invoice numbers are operational identifiers only; statutory numbering, tax/VAT, mandatory invoice fields, e-invoicing and jurisdictional compliance are not implemented.
- No bank statement reconciliation, payment gateway, cash application across multiple invoices, refunds, credit notes, bad-debt write-off or general-ledger posting is implemented.
- Currency totals are never combined across currencies.
- Payment recording is an internal confirmation event; it does not independently verify that funds arrived at a bank.
- Production use requires PostgreSQL migrations, concurrency tests, independent security review, audit retention policy and reconciliation with the company's accounting system.
