"""Commercial credit, receivables and payment allocation.

This is an operational AR subledger, not a statutory accounting or tax engine.
"""
from __future__ import annotations

import secrets
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, timedelta

from .business import BusinessCore, BusinessError, _identifier
from .security import require

FINANCE_SCHEMA = """
CREATE TABLE IF NOT EXISTS customer_credit_terms (
    org_id TEXT NOT NULL,
    customer_id TEXT NOT NULL,
    credit_limit_minor INTEGER NOT NULL CHECK (credit_limit_minor >= 0),
    payment_terms_days INTEGER NOT NULL CHECK (payment_terms_days BETWEEN 0 AND 365),
    currency TEXT NOT NULL CHECK (currency IN ('EUR','USD','GBP','IRR','AED')),
    updated_by TEXT NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY(org_id, customer_id),
    FOREIGN KEY(customer_id, org_id) REFERENCES customers(id, org_id)
);
CREATE TABLE IF NOT EXISTS ar_invoices (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    invoice_number TEXT NOT NULL,
    sales_order_id TEXT NOT NULL,
    customer_id TEXT NOT NULL,
    currency TEXT NOT NULL,
    subtotal_minor INTEGER NOT NULL CHECK (subtotal_minor >= 0),
    paid_minor INTEGER NOT NULL DEFAULT 0 CHECK (paid_minor >= 0 AND paid_minor <= subtotal_minor),
    issued_at REAL NOT NULL,
    due_date TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','partially_paid','paid','void')),
    issued_by TEXT NOT NULL,
    UNIQUE(id, org_id),
    UNIQUE(org_id, invoice_number),
    UNIQUE(org_id, sales_order_id),
    FOREIGN KEY(sales_order_id, org_id) REFERENCES sales_orders(id, org_id),
    FOREIGN KEY(customer_id, org_id) REFERENCES customers(id, org_id)
);
CREATE TABLE IF NOT EXISTS ar_invoice_lines (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    invoice_id TEXT NOT NULL,
    product_id TEXT NOT NULL,
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    unit_price_minor INTEGER NOT NULL CHECK (unit_price_minor >= 0),
    line_total_minor INTEGER NOT NULL CHECK (line_total_minor >= 0),
    FOREIGN KEY(invoice_id, org_id) REFERENCES ar_invoices(id, org_id)
);
CREATE TABLE IF NOT EXISTS ar_payments (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    customer_id TEXT NOT NULL,
    currency TEXT NOT NULL,
    amount_minor INTEGER NOT NULL CHECK (amount_minor > 0),
    payment_reference TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    received_at REAL NOT NULL,
    received_by TEXT NOT NULL,
    UNIQUE(id, org_id),
    UNIQUE(org_id, idempotency_key),
    FOREIGN KEY(customer_id, org_id) REFERENCES customers(id, org_id)
);
CREATE TABLE IF NOT EXISTS ar_payment_allocations (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    payment_id TEXT NOT NULL,
    invoice_id TEXT NOT NULL,
    amount_minor INTEGER NOT NULL CHECK (amount_minor > 0),
    allocated_at REAL NOT NULL,
    FOREIGN KEY(payment_id, org_id) REFERENCES ar_payments(id, org_id),
    FOREIGN KEY(invoice_id, org_id) REFERENCES ar_invoices(id, org_id)
);
CREATE INDEX IF NOT EXISTS idx_ar_invoices_due ON ar_invoices(org_id, status, due_date);
CREATE INDEX IF NOT EXISTS idx_ar_invoices_customer ON ar_invoices(org_id, customer_id, currency);
CREATE INDEX IF NOT EXISTS idx_ar_payments_customer ON ar_payments(org_id, customer_id, received_at);
CREATE TABLE IF NOT EXISTS landed_cost_adjustments (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    cost_layer_id TEXT NOT NULL,
    category TEXT NOT NULL CHECK (category IN ('freight','insurance','customs','cold_chain','handling','other')),
    amount_minor INTEGER NOT NULL CHECK (amount_minor > 0),
    currency TEXT NOT NULL CHECK (currency IN ('EUR','USD','GBP','IRR','AED')),
    reference TEXT NOT NULL,
    description TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    recorded_by TEXT NOT NULL,
    recorded_at REAL NOT NULL,
    UNIQUE(org_id, idempotency_key),
    FOREIGN KEY(cost_layer_id, org_id) REFERENCES inventory_cost_layers(id, org_id)
);
CREATE INDEX IF NOT EXISTS idx_landed_cost_layer
    ON landed_cost_adjustments(org_id, cost_layer_id, recorded_at);
"""


class FinanceCore:
    def __init__(self, conn: sqlite3.Connection, ledger, inventory: BusinessCore):
        self.conn = conn
        self.ledger = ledger
        self.inventory = inventory
        self.conn.executescript(FINANCE_SCHEMA)

    @contextmanager
    def _transaction(self) -> Iterator[None]:
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

    def _tenant(self, claims: dict, org_id: str, permission: str) -> str:
        require(claims, permission)
        org_id = _identifier(org_id, "organization id")
        if claims.get("org") != org_id:
            from .security import AuthError
            raise AuthError("cross-organization access denied")
        row = self.conn.execute("SELECT status FROM organizations WHERE id=?", (org_id,)).fetchone()
        if not row or row[0] != "active":
            raise BusinessError("unknown or suspended organization")
        return org_id

    @staticmethod
    def _currency(value: str) -> str:
        if value not in {"EUR", "USD", "GBP", "IRR", "AED"}:
            raise BusinessError("unsupported currency")
        return value

    def set_credit_terms(self, claims: dict, org_id: str, customer_id: str,
                         credit_limit_minor: int, payment_terms_days: int,
                         currency: str) -> None:
        org_id = self._tenant(claims, org_id, "finance:manage")
        customer_id = _identifier(customer_id, "customer id")
        if isinstance(credit_limit_minor, bool) or not isinstance(credit_limit_minor, int) or not 0 <= credit_limit_minor <= 10**15:
            raise BusinessError("credit limit must be a non-negative integer in minor currency units")
        if isinstance(payment_terms_days, bool) or not isinstance(payment_terms_days, int) or not 0 <= payment_terms_days <= 365:
            raise BusinessError("payment terms must be between 0 and 365 days")
        currency = self._currency(currency)
        with self._transaction():
            customer = self.conn.execute(
                "SELECT active FROM customers WHERE id=? AND org_id=?", (customer_id, org_id)
            ).fetchone()
            if not customer or not customer[0]:
                raise BusinessError("active customer required")
            self.conn.execute(
                """INSERT INTO customer_credit_terms
                   (org_id,customer_id,credit_limit_minor,payment_terms_days,currency,updated_by,updated_at)
                   VALUES(?,?,?,?,?,?,?)
                   ON CONFLICT(org_id,customer_id) DO UPDATE SET
                     credit_limit_minor=excluded.credit_limit_minor,
                     payment_terms_days=excluded.payment_terms_days,
                     currency=excluded.currency,
                     updated_by=excluded.updated_by,updated_at=excluded.updated_at""",
                (org_id, customer_id, credit_limit_minor, payment_terms_days,
                 currency, claims["sub"], time.time()),
            )
            self.ledger.append(claims["sub"], "finance.credit_terms.set", customer_id,
                               {"org": org_id, "credit_limit_minor": credit_limit_minor,
                                "payment_terms_days": payment_terms_days, "currency": currency})

    def credit_position(self, claims: dict, org_id: str, customer_id: str) -> dict:
        org_id = self._tenant(claims, org_id, "finance:read")
        customer_id = _identifier(customer_id, "customer id")
        terms = self.conn.execute(
            """SELECT credit_limit_minor,payment_terms_days,currency
               FROM customer_credit_terms WHERE customer_id=? AND org_id=?""",
            (customer_id, org_id),
        ).fetchone()
        if not terms:
            raise BusinessError("credit terms are not configured for this customer")
        outstanding = self.conn.execute(
            """SELECT COALESCE(SUM(subtotal_minor-paid_minor),0)
               FROM ar_invoices WHERE customer_id=? AND org_id=? AND currency=?
                 AND status IN ('open','partially_paid')""",
            (customer_id, org_id, terms[2]),
        ).fetchone()[0]
        open_orders = self.conn.execute(
            """SELECT COALESCE(SUM(sol.ordered_quantity*sol.unit_price_minor),0)
               FROM sales_orders so JOIN sales_order_lines sol
                 ON sol.sales_order_id=so.id AND sol.org_id=so.org_id
               WHERE so.customer_id=? AND so.org_id=? AND so.currency=?
                 AND so.status IN ('draft','approved','partially_fulfilled','fulfilled')
                 AND NOT EXISTS (
                   SELECT 1 FROM ar_invoices i
                   WHERE i.org_id=so.org_id AND i.sales_order_id=so.id
                 )""",
            (customer_id, org_id, terms[2]),
        ).fetchone()[0]
        exposure = outstanding + open_orders
        return {
            "customer_id": customer_id, "currency": terms[2],
            "credit_limit_minor": terms[0], "payment_terms_days": terms[1],
            "receivables_minor": outstanding, "open_order_value_minor": open_orders,
            "total_exposure_minor": exposure,
            "available_credit_minor": max(0, terms[0] - exposure),
            "over_limit": exposure > terms[0],
        }

    def issue_invoice(self, claims: dict, org_id: str, invoice_id: str,
                      invoice_number: str, sales_order_id: str) -> None:
        org_id = self._tenant(claims, org_id, "invoice:issue")
        invoice_id = _identifier(invoice_id, "invoice id")
        invoice_number = _identifier(invoice_number, "invoice number")
        sales_order_id = _identifier(sales_order_id, "sales order id")
        with self._transaction():
            order = self.conn.execute(
                """SELECT customer_id,status,currency FROM sales_orders
                   WHERE id=? AND org_id=?""", (sales_order_id, org_id)
            ).fetchone()
            if not order or order[1] != "fulfilled":
                raise BusinessError("only fully fulfilled sales orders can be invoiced")
            if self.conn.execute(
                "SELECT 1 FROM ar_invoices WHERE sales_order_id=? AND org_id=?",
                (sales_order_id, org_id),
            ).fetchone():
                raise BusinessError("sales order already has an invoice")
            terms = self.conn.execute(
                """SELECT payment_terms_days,currency FROM customer_credit_terms
                   WHERE customer_id=? AND org_id=?""", (order[0], org_id)
            ).fetchone()
            if terms and terms[1] != order[2]:
                raise BusinessError("sales order currency does not match customer credit currency")
            terms_days = terms[0] if terms else 0
            lines = self.conn.execute(
                """SELECT product_id,ordered_quantity,unit_price_minor
                   FROM sales_order_lines WHERE sales_order_id=? AND org_id=?""",
                (sales_order_id, org_id),
            ).fetchall()
            total = sum(quantity * price for _, quantity, price in lines)
            issued_at = time.time()
            due_date = (date.today() + timedelta(days=terms_days)).isoformat()
            self.conn.execute(
                """INSERT INTO ar_invoices
                   (id,org_id,invoice_number,sales_order_id,customer_id,currency,
                    subtotal_minor,issued_at,due_date,issued_by)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (invoice_id, org_id, invoice_number, sales_order_id, order[0],
                 order[2], total, issued_at, due_date, claims["sub"]),
            )
            for product_id, quantity, price in lines:
                self.conn.execute(
                    """INSERT INTO ar_invoice_lines
                       (id,org_id,invoice_id,product_id,quantity,unit_price_minor,line_total_minor)
                       VALUES(?,?,?,?,?,?,?)""",
                    (secrets.token_hex(12), org_id, invoice_id, product_id,
                     quantity, price, quantity * price),
                )
            self.ledger.append(claims["sub"], "finance.invoice.issue", invoice_id,
                               {"org": org_id, "sales_order": sales_order_id,
                                "customer": order[0], "currency": order[2],
                                "subtotal_minor": total, "due_date": due_date})

    def record_payment(self, claims: dict, org_id: str, payment_id: str,
                       invoice_id: str, amount_minor: int, payment_reference: str,
                       idempotency_key: str) -> str:
        org_id = self._tenant(claims, org_id, "payment:record")
        payment_id = _identifier(payment_id, "payment id")
        invoice_id = _identifier(invoice_id, "invoice id")
        idempotency_key = _identifier(idempotency_key, "idempotency key")
        if isinstance(amount_minor, bool) or not isinstance(amount_minor, int) or not 0 < amount_minor <= 10**15:
            raise BusinessError("payment amount must be a positive integer in minor currency units")
        if not isinstance(payment_reference, str) or not payment_reference.strip() or len(payment_reference.strip()) > 120:
            raise BusinessError("payment reference is required (max 120 characters)")
        with self._transaction():
            prior = self.conn.execute(
                """SELECT p.id,a.invoice_id,a.amount_minor,p.payment_reference
                   FROM ar_payments p
                   JOIN ar_payment_allocations a ON a.payment_id=p.id AND a.org_id=p.org_id
                   WHERE p.org_id=? AND p.idempotency_key=?""",
                (org_id, idempotency_key),
            ).fetchone()
            if prior:
                if (prior[1], prior[2], prior[3]) != (
                    invoice_id, amount_minor, payment_reference.strip()
                ):
                    raise BusinessError("idempotency key was already used for a different payment")
                return prior[0]
            invoice = self.conn.execute(
                """SELECT customer_id,currency,subtotal_minor,paid_minor,status
                   FROM ar_invoices WHERE id=? AND org_id=?""", (invoice_id, org_id)
            ).fetchone()
            if not invoice or invoice[4] not in {"open", "partially_paid"}:
                raise BusinessError("open invoice required")
            outstanding = invoice[2] - invoice[3]
            if amount_minor > outstanding:
                raise BusinessError("payment exceeds invoice outstanding balance")
            payment_id = _identifier(payment_id, "payment id")
            self.conn.execute(
                """INSERT INTO ar_payments
                   (id,org_id,customer_id,currency,amount_minor,payment_reference,
                    idempotency_key,received_at,received_by)
                   VALUES(?,?,?,?,?,?,?,?,?)""",
                (payment_id, org_id, invoice[0], invoice[1], amount_minor,
                 payment_reference.strip(), idempotency_key, time.time(), claims["sub"]),
            )
            self.conn.execute(
                """INSERT INTO ar_payment_allocations
                   (id,org_id,payment_id,invoice_id,amount_minor,allocated_at)
                   VALUES(?,?,?,?,?,?)""",
                (secrets.token_hex(12), org_id, payment_id, invoice_id, amount_minor, time.time()),
            )
            new_paid = invoice[3] + amount_minor
            status = "paid" if new_paid == invoice[2] else "partially_paid"
            self.conn.execute(
                "UPDATE ar_invoices SET paid_minor=?,status=? WHERE id=? AND org_id=?",
                (new_paid, status, invoice_id, org_id),
            )
            self.ledger.append(claims["sub"], "finance.payment.receive", payment_id,
                               {"org": org_id, "invoice": invoice_id,
                                "amount_minor": amount_minor, "currency": invoice[1],
                                "payment_reference": payment_reference.strip()})
            return payment_id

    def invoice_record(self, claims: dict, org_id: str, invoice_id: str) -> dict:
        org_id = self._tenant(claims, org_id, "finance:read")
        invoice_id = _identifier(invoice_id, "invoice id")
        row = self.conn.execute(
            """SELECT id,invoice_number,sales_order_id,customer_id,currency,
                      subtotal_minor,paid_minor,issued_at,due_date,status
               FROM ar_invoices WHERE id=? AND org_id=?""", (invoice_id, org_id)
        ).fetchone()
        if not row:
            raise BusinessError("unknown invoice")
        lines = self.conn.execute(
            """SELECT product_id,quantity,unit_price_minor,line_total_minor
               FROM ar_invoice_lines WHERE invoice_id=? AND org_id=? ORDER BY id""",
            (invoice_id, org_id),
        ).fetchall()
        return {
            "id": row[0], "invoice_number": row[1], "sales_order_id": row[2],
            "customer_id": row[3], "currency": row[4], "subtotal_minor": row[5],
            "paid_minor": row[6], "outstanding_minor": row[5] - row[6],
            "issued_at": row[7], "due_date": row[8], "status": row[9],
            "lines": [{"product_id": r[0], "quantity": r[1],
                       "unit_price_minor": r[2], "line_total_minor": r[3]} for r in lines],
        }

    def customer_statement(self, claims: dict, org_id: str, customer_id: str) -> dict:
        org_id = self._tenant(claims, org_id, "finance:read")
        customer_id = _identifier(customer_id, "customer id")
        customer = self.conn.execute(
            "SELECT legal_name FROM customers WHERE id=? AND org_id=?",
            (customer_id, org_id),
        ).fetchone()
        if not customer:
            raise BusinessError("unknown customer")
        invoices = self.conn.execute(
            """SELECT id,invoice_number,currency,subtotal_minor,paid_minor,
                      issued_at,due_date,status
               FROM ar_invoices WHERE customer_id=? AND org_id=?
               ORDER BY issued_at,id""", (customer_id, org_id)
        ).fetchall()
        rows = [{
            "invoice_id": r[0], "invoice_number": r[1], "currency": r[2],
            "subtotal_minor": r[3], "paid_minor": r[4],
            "outstanding_minor": r[3] - r[4], "issued_at": r[5],
            "due_date": r[6], "status": r[7],
        } for r in invoices]
        totals = {}
        for row in rows:
            item = totals.setdefault(row["currency"], {"invoiced_minor": 0, "paid_minor": 0, "outstanding_minor": 0})
            item["invoiced_minor"] += row["subtotal_minor"]
            item["paid_minor"] += row["paid_minor"]
            item["outstanding_minor"] += row["outstanding_minor"]
        return {"customer_id": customer_id, "legal_name": customer[0],
                "invoices": rows, "totals_by_currency": totals}

    def aging_report(self, claims: dict, org_id: str, as_of: str | None = None) -> dict:
        org_id = self._tenant(claims, org_id, "finance:read")
        try:
            cutoff = date.fromisoformat(as_of) if as_of else date.today()
        except ValueError as exc:
            raise BusinessError("as_of must be an ISO date") from exc
        rows = self.conn.execute(
            """SELECT i.id,i.invoice_number,i.customer_id,c.legal_name,i.currency,
                      i.subtotal_minor-i.paid_minor,i.due_date
               FROM ar_invoices i JOIN customers c
                 ON c.id=i.customer_id AND c.org_id=i.org_id
               WHERE i.org_id=? AND i.status IN ('open','partially_paid')
               ORDER BY i.due_date,i.invoice_number""", (org_id,)
        ).fetchall()
        invoices = []
        totals = {}
        for row in rows:
            due = date.fromisoformat(row[6])
            days_overdue = max(0, (cutoff - due).days)
            bucket = "current" if days_overdue == 0 else (
                "1_30" if days_overdue <= 30 else "31_60" if days_overdue <= 60
                else "61_90" if days_overdue <= 90 else "over_90"
            )
            invoices.append({
                "invoice_id": row[0], "invoice_number": row[1],
                "customer_id": row[2], "customer_name": row[3],
                "currency": row[4], "outstanding_minor": row[5],
                "due_date": row[6], "days_overdue": days_overdue, "aging_bucket": bucket,
            })
            item = totals.setdefault(row[4], {
                "current": 0, "1_30": 0, "31_60": 0, "61_90": 0, "over_90": 0,
            })
            item[bucket] += row[5]
        return {"as_of": cutoff.isoformat(), "invoices": invoices, "totals_by_currency": totals}


    def record_landed_cost(
        self, claims: dict, org_id: str, receipt_id: str, category: str,
        amount_minor: int, currency: str, reference: str,
        description: str, idempotency_key: str,
    ) -> str:
        org_id = self._tenant(claims, org_id, "finance:manage")
        receipt_id = _identifier(receipt_id, "goods receipt id")
        idempotency_key = _identifier(idempotency_key, "idempotency key")
        if category not in {"freight", "insurance", "customs", "cold_chain", "handling", "other"}:
            raise BusinessError("unsupported landed-cost category")
        if isinstance(amount_minor, bool) or not isinstance(amount_minor, int) or not 1 <= amount_minor <= 10**15:
            raise BusinessError("landed cost must be a positive integer in minor currency units")
        currency = self._currency(currency)
        if not isinstance(reference, str) or not reference.strip() or len(reference.strip()) > 120:
            raise BusinessError("source reference is required (max 120 characters)")
        if not isinstance(description, str) or not description.strip() or len(description.strip()) > 500:
            raise BusinessError("description is required (max 500 characters)")
        with self._transaction():
            prior = self.conn.execute(
                """SELECT id,cost_layer_id,category,amount_minor,currency,reference,description
                   FROM landed_cost_adjustments WHERE org_id=? AND idempotency_key=?""",
                (org_id, idempotency_key),
            ).fetchone()
            layer = self.conn.execute(
                """SELECT l.id,l.quantity,l.remaining_quantity,l.currency
                   FROM goods_receipts gr
                   JOIN inventory_cost_layers l
                     ON l.goods_receipt_id=gr.id AND l.org_id=gr.org_id
                   WHERE gr.id=? AND gr.org_id=?""",
                (receipt_id, org_id),
            ).fetchone()
            if not layer:
                raise BusinessError("goods receipt cost layer not found")
            layer_id, quantity, remaining, layer_currency = layer
            if prior:
                expected = (category, amount_minor, currency, reference.strip(), description.strip())
                if prior[1] != layer_id or prior[2:] != expected:
                    raise BusinessError("idempotency key was already used with a different landed cost")
                return prior[0]
            if layer_currency != currency:
                raise BusinessError("landed cost currency must match the receipt purchase currency")
            if quantity != remaining:
                raise BusinessError("landed costs must be recorded before any units from the receipt are dispatched")
            self.conn.execute(
                """INSERT INTO landed_cost_adjustments
                   (id,org_id,cost_layer_id,category,amount_minor,currency,reference,
                    description,idempotency_key,recorded_by,recorded_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (secrets.token_hex(16), org_id, layer_id, category, amount_minor,
                 currency, reference.strip(), description.strip(), idempotency_key,
                 claims["sub"], time.time()),
            )
            adjustment_id = self.conn.execute(
                "SELECT id FROM landed_cost_adjustments WHERE org_id=? AND idempotency_key=?",
                (org_id, idempotency_key),
            ).fetchone()[0]
            self.ledger.append(
                claims["sub"], "finance.landed_cost.record", adjustment_id,
                {"org": org_id, "receipt": receipt_id, "cost_layer": layer_id,
                 "category": category, "amount_minor": amount_minor,
                 "currency": currency, "reference": reference.strip()},
            )
            return adjustment_id

    def landed_costs_for_receipt(self, claims: dict, org_id: str, receipt_id: str) -> dict:
        org_id = self._tenant(claims, org_id, "finance:read")
        receipt_id = _identifier(receipt_id, "goods receipt id")
        receipt = self.conn.execute(
            """SELECT gr.id,gr.purchase_order_id,gr.line_id,gr.batch_id,
                      gr.warehouse_id,gr.quantity,l.currency,l.unit_cost_minor
               FROM goods_receipts gr
               JOIN inventory_cost_layers l
                 ON l.goods_receipt_id=gr.id AND l.org_id=gr.org_id
               WHERE gr.id=? AND gr.org_id=?""",
            (receipt_id, org_id),
        ).fetchone()
        if not receipt:
            raise BusinessError("goods receipt not found")
        adjustments = self.conn.execute(
            """SELECT id,category,amount_minor,currency,reference,description,
                      recorded_by,recorded_at
               FROM landed_cost_adjustments
               WHERE org_id=? AND cost_layer_id=(
                   SELECT id FROM inventory_cost_layers
                   WHERE org_id=? AND goods_receipt_id=?
               ) ORDER BY recorded_at,id""",
            (org_id, org_id, receipt_id),
        ).fetchall()
        total = sum(row[2] for row in adjustments)
        return {
            "receipt_id": receipt[0], "purchase_order_id": receipt[1],
            "purchase_order_line_id": receipt[2], "batch_id": receipt[3],
            "warehouse_id": receipt[4], "received_quantity": receipt[5],
            "purchase_currency": receipt[6], "purchase_unit_cost_minor": receipt[7],
            "landed_cost_total_minor": total,
            "landed_unit_cost_minor_rounded": receipt[7] + (total // receipt[5]),
            "unallocated_rounding_remainder_minor": total % receipt[5],
            "adjustments": [
                {"id": row[0], "category": row[1], "amount_minor": row[2],
                 "currency": row[3], "reference": row[4], "description": row[5],
                 "recorded_by": row[6], "recorded_at": row[7]}
                for row in adjustments
            ],
            "scope_note": "Landed costs are recorded in the purchase currency and allocated proportionally across received units using integer minor-unit arithmetic.",
        }

    def profitability_report(self, claims: dict, org_id: str) -> dict:
        """Gross contribution by product/customer; never mixes currencies."""
        org_id = self._tenant(claims, org_id, "finance:read")
        rows = self.conn.execute(
            """SELECT bp.id,bp.name,c.id,c.legal_name,so.currency,a.currency,
                      SUM(a.quantity*sol.unit_price_minor),
                      SUM(CASE WHEN a.unit_cost_minor IS NOT NULL
                                    AND a.currency=so.currency
                               THEN COALESCE(v.cost_total_minor,a.quantity*a.unit_cost_minor) ELSE 0 END),
                      SUM(CASE WHEN a.unit_cost_minor IS NULL
                                    OR a.currency IS NULL
                                    OR a.currency!=so.currency
                               THEN a.quantity ELSE 0 END),
                      SUM(CASE WHEN a.unit_cost_minor IS NOT NULL
                                    AND a.currency=so.currency
                               THEN a.quantity ELSE 0 END),
                      SUM(a.quantity)
               FROM sales_fulfillment_cost_allocations a
               JOIN sales_fulfillment_lines fl
                 ON fl.id=a.fulfillment_line_id
               JOIN sales_order_lines sol
                 ON sol.id=fl.sales_order_line_id AND sol.org_id=fl.org_id
               JOIN sales_fulfillments sf
                 ON sf.id=fl.fulfillment_id AND sf.org_id=fl.org_id
               LEFT JOIN sales_fulfillment_cost_amounts v
                 ON v.allocation_id=a.id AND v.org_id=a.org_id
               JOIN sales_orders so
                 ON so.id=sf.sales_order_id AND so.org_id=sf.org_id
               JOIN customers c ON c.id=so.customer_id AND c.org_id=so.org_id
               JOIN business_products bp ON bp.id=sol.product_id AND bp.org_id=sol.org_id
               WHERE a.org_id=?
               GROUP BY bp.id,bp.name,c.id,c.legal_name,so.currency,a.currency
               ORDER BY bp.name,c.legal_name,so.currency,a.currency""",
            (org_id,),
        ).fetchall()
        details = []
        products = {}
        customers = {}
        for row in rows:
            product_id, product_name, customer_id, customer_name = row[:4]
            sales_currency, cost_currency = row[4], row[5]
            revenue, same_currency_cogs, uncosted_qty, costed_qty, quantity = row[6:11]
            comparable = cost_currency == sales_currency and uncosted_qty == 0
            gross_profit = revenue - same_currency_cogs if comparable else None
            margin_bps = round(gross_profit * 10000 / revenue) if gross_profit is not None and revenue else None
            item = {
                "product_id": product_id, "product_name": product_name,
                "customer_id": customer_id, "customer_name": customer_name,
                "sales_currency": sales_currency, "cost_currency": cost_currency,
                "quantity": quantity, "revenue_minor": revenue,
                "cost_minor": same_currency_cogs if cost_currency == sales_currency else None,
                "costed_quantity": costed_qty, "uncosted_or_fx_quantity": uncosted_qty,
                "gross_profit_minor": gross_profit, "gross_margin_bps": margin_bps,
                "margin_comparable": comparable,
            }
            details.append(item)
            for bucket, key, name in (
                (products, product_id, product_name),
                (customers, customer_id, customer_name),
            ):
                aggregate = bucket.setdefault((key, sales_currency), {
                    "id": key, "name": name, "currency": sales_currency,
                    "quantity": 0, "revenue_minor": 0, "comparable_cost_minor": 0,
                    "comparable_revenue_minor": 0, "uncosted_or_fx_quantity": 0,
                })
                aggregate["quantity"] += quantity
                aggregate["revenue_minor"] += revenue
                aggregate["uncosted_or_fx_quantity"] += uncosted_qty
                if comparable:
                    aggregate["comparable_cost_minor"] += same_currency_cogs
                    aggregate["comparable_revenue_minor"] += revenue
        def finalize(bucket):
            output = []
            for item in bucket.values():
                if item["uncosted_or_fx_quantity"] == 0:
                    item["gross_profit_minor"] = item["revenue_minor"] - item["comparable_cost_minor"]
                    item["gross_margin_bps"] = (
                        round(item["gross_profit_minor"] * 10000 / item["revenue_minor"])
                        if item["revenue_minor"] else None
                    )
                    item["margin_comparable"] = True
                else:
                    item["gross_profit_minor"] = None
                    item["gross_margin_bps"] = None
                    item["margin_comparable"] = False
                item.pop("comparable_cost_minor")
                item.pop("comparable_revenue_minor")
                output.append(item)
            return sorted(output, key=lambda x: (x["name"], x["currency"]))
        return {
            "method": "fulfilled revenue less receipt-layer acquisition cost",
            "scope_note": "Excludes freight, insurance, duties, rebates, discounts, tax and overhead. FX conversion is not performed.",
            "details": details,
            "by_product": finalize(products),
            "by_customer": finalize(customers),
        }

    def inventory_capital_report(self, claims: dict, org_id: str) -> dict:
        org_id = self._tenant(claims, org_id, "finance:read")
        stock_rows = self.conn.execute(
            """SELECT bp.id,bp.name,SUM(ib.on_hand),SUM(ib.reserved)
               FROM inventory_balances ib
               JOIN batches b ON b.id=ib.batch_id AND b.org_id=ib.org_id
               JOIN business_products bp ON bp.id=b.product_id AND bp.org_id=b.org_id
               WHERE ib.org_id=?
               GROUP BY bp.id,bp.name ORDER BY bp.name""", (org_id,)
        ).fetchall()
        layer_rows = self.conn.execute(
            """SELECT bp.id,l.currency,l.remaining_quantity,
                      l.quantity*l.unit_cost_minor
                        + COALESCE((
                            SELECT SUM(adj.amount_minor) FROM landed_cost_adjustments adj
                            WHERE adj.org_id=l.org_id AND adj.cost_layer_id=l.id
                          ),0)
                        - COALESCE((
                            SELECT SUM(COALESCE(v.cost_total_minor,a.quantity*a.unit_cost_minor))
                            FROM sales_fulfillment_cost_allocations a
                            LEFT JOIN sales_fulfillment_cost_amounts v
                              ON v.allocation_id=a.id AND v.org_id=a.org_id
                            WHERE a.org_id=l.org_id AND a.cost_layer_id=l.id
                          ),0)
               FROM inventory_cost_layers l
               JOIN batches b ON b.id=l.batch_id AND b.org_id=l.org_id
               JOIN business_products bp ON bp.id=b.product_id AND bp.org_id=b.org_id
               WHERE l.org_id=? AND l.remaining_quantity>0""", (org_id,)
        ).fetchall()
        costs = {}
        for product_id, currency, quantity, value in layer_rows:
            entry = costs.setdefault((product_id, currency), {
                "currency": currency, "costed_quantity": 0, "inventory_cost_minor": 0,
            })
            entry["costed_quantity"] += quantity
            entry["inventory_cost_minor"] += value
        by_product = {}
        for (product_id, _), value in costs.items():
            by_product.setdefault(product_id, []).append(value)
        result = []
        for product_id, name, on_hand, reserved in stock_rows:
            layers = by_product.get(product_id, [])
            costed = sum(x["costed_quantity"] for x in layers)
            result.append({
                "product_id": product_id, "product_name": name,
                "on_hand_quantity": on_hand, "reserved_quantity": reserved,
                "available_quantity": on_hand - reserved,
                "cost_layers_by_currency": sorted(layers, key=lambda x: x["currency"]),
                "uncosted_or_reconciliation_quantity": on_hand - costed,
                "valuation_complete": on_hand == costed and len({x["currency"] for x in layers}) <= 1,
            })
        return {
            "products": result,
            "scope_note": "Inventory capital includes recorded purchase-receipt landed-cost adjustments. Remaining value is receipt cost plus landed costs less cost allocated to fulfilled units. Manual stock adjustments/receipts without procurement provenance are shown as reconciliation quantity.",
        }

    def replenishment_report(
        self, claims: dict, org_id: str, window_days: int = 90,
        lead_time_days: int = 30, safety_stock_days: int = 14,
        permission: str = "finance:read",
    ) -> dict:
        org_id = self._tenant(claims, org_id, permission)
        for value, label, minimum, maximum in (
            (window_days, "window_days", 7, 365),
            (lead_time_days, "lead_time_days", 0, 365),
            (safety_stock_days, "safety_stock_days", 0, 365),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
                raise BusinessError(f"{label} must be between {minimum} and {maximum}")
        cutoff = time.time() - window_days * 86400
        as_of_date = date.today()
        today_text = as_of_date.isoformat()
        expiring_30d = (as_of_date + timedelta(days=30)).isoformat()
        products = self.conn.execute(
            """SELECT bp.id,bp.name,
                      COALESCE(SUM(ib.on_hand),0),
                      COALESCE(SUM(ib.reserved),0),
                      COALESCE(SUM(CASE WHEN b.status='released' AND b.expiry>=?
                                        THEN ib.on_hand ELSE 0 END),0),
                      COALESCE(SUM(CASE WHEN b.status='released' AND b.expiry>=?
                                        THEN ib.reserved ELSE 0 END),0),
                      COALESCE(SUM(CASE WHEN b.status='quarantine'
                                        THEN ib.on_hand ELSE 0 END),0),
                      COALESCE(SUM(CASE WHEN b.status IN ('recalled','blocked')
                                        THEN ib.on_hand ELSE 0 END),0),
                      COALESCE(SUM(CASE WHEN b.status='expired' OR b.expiry<?
                                        THEN ib.on_hand ELSE 0 END),0),
                      COALESCE(SUM(CASE WHEN b.status='released'
                                        AND b.expiry BETWEEN ? AND ?
                                        THEN ib.on_hand ELSE 0 END),0)
               FROM business_products bp
               LEFT JOIN batches b ON b.product_id=bp.id AND b.org_id=bp.org_id
               LEFT JOIN inventory_balances ib
                 ON ib.batch_id=b.id AND ib.org_id=b.org_id
               WHERE bp.org_id=? AND bp.active=1
               GROUP BY bp.id,bp.name ORDER BY bp.name""",
            (today_text,today_text,today_text,today_text,expiring_30d,org_id),
        ).fetchall()
        demand_rows = self.conn.execute(
            """SELECT sol.product_id,SUM(fl.quantity)
               FROM sales_fulfillment_lines fl
               JOIN sales_fulfillments sf
                 ON sf.id=fl.fulfillment_id AND sf.org_id=fl.org_id
               JOIN sales_order_lines sol
                 ON sol.id=fl.sales_order_line_id AND sol.org_id=fl.org_id
               WHERE fl.org_id=? AND sf.fulfilled_at>=?
               GROUP BY sol.product_id""", (org_id, cutoff)
        ).fetchall()
        demand = {row[0]: row[1] for row in demand_rows}
        output = []
        horizon = lead_time_days + safety_stock_days
        receipt_cutoff = (as_of_date + timedelta(days=lead_time_days)).isoformat()
        inbound_rows = self.conn.execute(
            """SELECT pol.product_id,
                      COALESCE(SUM(CASE
                        WHEN po.status IN ('approved','partially_received')
                         AND s.qualification_status='approved'
                         AND po.expected_delivery_date BETWEEN ? AND ?
                        THEN pol.ordered_quantity-pol.received_quantity ELSE 0 END),0),
                      COALESCE(SUM(CASE
                        WHEN po.status IN ('approved','partially_received')
                         AND s.qualification_status='approved'
                         AND po.expected_delivery_date<?
                        THEN pol.ordered_quantity-pol.received_quantity ELSE 0 END),0),
                      COALESCE(SUM(CASE
                        WHEN po.status IN ('approved','partially_received')
                         AND s.qualification_status='approved'
                         AND po.expected_delivery_date IS NULL
                        THEN pol.ordered_quantity-pol.received_quantity ELSE 0 END),0),
                      COALESCE(SUM(CASE
                        WHEN po.status IN ('approved','partially_received')
                         AND s.qualification_status!='approved'
                        THEN pol.ordered_quantity-pol.received_quantity ELSE 0 END),0)
               FROM purchase_order_lines pol
               JOIN purchase_orders po
                 ON po.id=pol.purchase_order_id AND po.org_id=pol.org_id
               JOIN suppliers s ON s.id=po.supplier_id AND s.org_id=po.org_id
               WHERE pol.org_id=? AND po.status IN ('approved','partially_received')
               GROUP BY pol.product_id""",
            (today_text, receipt_cutoff, today_text, org_id),
        ).fetchall()
        inbound = {
            row[0]: {
                "confirmed_within_lead_time": row[1],
                "overdue_open": row[2],
                "undated_open": row[3],
                "unqualified_supplier_open": row[4],
            }
            for row in inbound_rows
        }
        for (product_id, name, on_hand, reserved, saleable_on_hand,
             saleable_reserved, quarantine_quantity, recalled_or_blocked_quantity,
             expired_quantity, expiring_30d_quantity) in products:
            shipped = demand.get(product_id, 0)
            daily = shipped / window_days
            reorder_point = int(daily * horizon + 0.999999)
            available = max(saleable_on_hand - saleable_reserved, 0)
            excluded_stock = max(on_hand - saleable_on_hand, 0)
            inbound_item = inbound.get(product_id, {})
            confirmed_incoming = inbound_item.get("confirmed_within_lead_time", 0)
            projected_available = available + confirmed_incoming
            days_cover = round(available / daily, 1) if daily else None
            projected_days_cover = round(projected_available / daily, 1) if daily else None
            alerts = []
            if quarantine_quantity:
                alerts.append("quarantine_stock_excluded")
            if recalled_or_blocked_quantity:
                alerts.append("recalled_or_blocked_stock_excluded")
            if expired_quantity:
                alerts.append("expired_stock_excluded")
            if expiring_30d_quantity:
                alerts.append("released_stock_expiring_within_30_days")
            if excluded_stock and daily and available <= reorder_point:
                alerts.append("saleable_stock_shortage")
            if inbound_item.get("overdue_open", 0):
                alerts.append("overdue_purchase_order_not_counted")
            if inbound_item.get("undated_open", 0):
                alerts.append("undated_purchase_order_not_counted")
            if inbound_item.get("unqualified_supplier_open", 0):
                alerts.append("unqualified_supplier_supply_not_counted")
            if daily and projected_available <= reorder_point:
                alerts.append("shortage_after_confirmed_inbound")
            output.append({
                "product_id": product_id, "product_name": name,
                "window_days": window_days, "shipped_quantity": shipped,
                "average_daily_demand": round(daily, 4),
                "physical_on_hand_stock": on_hand,
                "physical_reserved_stock": reserved,
                "saleable_on_hand_stock": saleable_on_hand,
                "saleable_reserved_stock": saleable_reserved,
                "quarantine_stock": quarantine_quantity,
                "recalled_or_blocked_stock": recalled_or_blocked_quantity,
                "expired_stock": expired_quantity,
                "expiring_within_30_days_stock": expiring_30d_quantity,
                "excluded_from_saleable_stock": excluded_stock,
                "confirmed_incoming_within_lead_time": confirmed_incoming,
                "overdue_open_purchase_order_units": inbound_item.get("overdue_open", 0),
                "undated_open_purchase_order_units": inbound_item.get("undated_open", 0),
                "unqualified_supplier_open_units": inbound_item.get("unqualified_supplier_open", 0),
                "projected_available_stock": projected_available,
                "projected_days_of_cover": projected_days_cover,
                "inventory_alerts": alerts,
                "available_stock": available, "days_of_cover": days_cover,
                "lead_time_days": lead_time_days,
                "safety_stock_days": safety_stock_days,
                "reorder_point_quantity": reorder_point,
                "suggested_reorder_quantity": max(0, reorder_point - projected_available),
                "reorder_recommended": projected_available <= reorder_point if daily else False,
                "signal": "insufficient_demand_history" if not daily else (
                    "reorder" if projected_available <= reorder_point else "covered"
                ),
            })
        return {
            "as_of": date.today().isoformat(),
            "demand_method": f"trailing {window_days}-day fulfilled-unit run rate",
            "products": output,
            "scope_note": "A transparent baseline, not a statistical/ML forecast. Configure lead time and safety stock for each SKU and review seasonality, promotions and stock-outs before purchase decisions.",
        }


    def procurement_decision_engine(
        self, claims: dict, org_id: str, window_days: int = 90,
        lead_time_days: int = 30, safety_stock_days: int = 14,
    ) -> dict:
        """Explainable reorder candidates joined to qualified-supplier price evidence."""
        org_id = self._tenant(claims, org_id, "procurement:read")
        stock = self.replenishment_report(
            claims, org_id, window_days, lead_time_days, safety_stock_days,
            permission="procurement:read",
        )
        today = date.today().isoformat()
        decisions = []
        for product in stock["products"]:
            if not product["reorder_recommended"] or product["suggested_reorder_quantity"] <= 0:
                continue
            rows = self.conn.execute(
                """SELECT s.id,s.legal_name,po.currency,
                          SUM(pol.ordered_quantity),
                          SUM(pol.ordered_quantity*pol.unit_price_minor),
                          COUNT(DISTINCT po.id)
                   FROM suppliers s
                   JOIN purchase_orders po ON po.supplier_id=s.id AND po.org_id=s.org_id
                   JOIN purchase_order_lines pol
                     ON pol.purchase_order_id=po.id AND pol.org_id=po.org_id
                   WHERE s.org_id=? AND s.qualification_status='approved'
                     AND pol.product_id=?
                     AND po.status IN ('approved','partially_received','received')
                   GROUP BY s.id,s.legal_name,po.currency
                   HAVING SUM(pol.ordered_quantity)>0
                   ORDER BY po.currency,s.legal_name COLLATE NOCASE""",
                (org_id, product["product_id"]),
            ).fetchall()
            candidates = []
            for supplier_id, supplier_name, currency, units, value, order_count in rows:
                delivery = self.conn.execute(
                    """SELECT COALESCE(SUM(pol.ordered_quantity),0),
                              COALESCE(SUM((SELECT SUM(gr.quantity)
                                FROM goods_receipts gr
                                WHERE gr.line_id=pol.id AND gr.org_id=pol.org_id
                                  AND date(gr.received_at,'unixepoch')<=po.expected_delivery_date)),0)
                       FROM purchase_orders po
                       JOIN purchase_order_lines pol
                         ON pol.purchase_order_id=po.id AND pol.org_id=po.org_id
                       WHERE po.org_id=? AND po.supplier_id=? AND pol.product_id=?
                         AND po.status IN ('approved','partially_received','received')
                         AND po.expected_delivery_date IS NOT NULL
                         AND po.expected_delivery_date<?""",
                    (org_id, supplier_id, product["product_id"], today),
                ).fetchone()
                due_units, on_time_units = delivery or (0, 0)
                candidates.append({
                    "supplier_id": supplier_id,
                    "supplier_name": supplier_name,
                    "currency": currency,
                    "weighted_unit_price_minor": round(value / units, 2),
                    "historical_ordered_units": units,
                    "historical_order_count": order_count,
                    "on_time_delivery_percent": round(on_time_units * 100 / due_units, 1) if due_units else None,
                    "delivery_evidence_units": due_units,
                    "price_basis": "quantity-weighted historical purchase-order unit price; same product and currency",
                })
            currencies = sorted({item["currency"] for item in candidates})
            candidate_supplier = None
            selection_status = "no_comparable_supplier_price"
            if candidates and len(currencies) == 1:
                ranked = sorted(candidates, key=lambda item: (
                    item["weighted_unit_price_minor"],
                    -(item["on_time_delivery_percent"] if item["on_time_delivery_percent"] is not None else -1),
                    item["supplier_name"].casefold(),
                ))
                candidate_supplier = ranked[0]
                selection_status = "lowest_observed_price_candidate"
            elif candidates and len(currencies) > 1:
                selection_status = "multiple_currencies_not_comparable"
            rationale = [
                f"saleable stock after dependable inbound: {product['projected_available_stock']} units",
                f"reorder point: {product['reorder_point_quantity']} units",
                f"fulfilled-unit demand over {window_days} days; lead time {lead_time_days} days; safety stock {safety_stock_days} days",
            ]
            warnings = []
            if product["overdue_open_purchase_order_units"]:
                warnings.append("overdue_inbound_excluded")
            if product["undated_open_purchase_order_units"]:
                warnings.append("undated_inbound_excluded")
            if product["unqualified_supplier_open_units"]:
                warnings.append("unqualified_supplier_inbound_excluded")
            if not candidates:
                warnings.append("no_approved_supplier_price_history")
            if len(currencies) > 1:
                warnings.append("cross_currency_comparison_blocked")
            if candidate_supplier and candidate_supplier["on_time_delivery_percent"] is None:
                warnings.append("delivery_evidence_insufficient")
            warnings.append("candidate_is_not_a_purchase_order_or_capacity_confirmation")
            decisions.append({
                "product_id": product["product_id"],
                "product_name": product["product_name"],
                "recommended_order_quantity": product["suggested_reorder_quantity"],
                "currency_comparison_status": selection_status,
                "candidate_supplier": candidate_supplier,
                "supplier_candidates": candidates,
                "supplier_candidate_count": len(candidates),
                "price_currencies_observed": currencies,
                "stock_position": product,
                "rationale": rationale,
                "warnings": warnings,
            })
        return {
            "as_of": stock["as_of"],
            "parameters": {
                "window_days": window_days,
                "lead_time_days": lead_time_days,
                "safety_stock_days": safety_stock_days,
            },
            "decision_count": len(decisions),
            "decisions": decisions,
            "methodology": "Deterministic decision support from released unexpired saleable stock, fulfilled-unit run rate, conservatively qualified inbound purchase orders, and same-product/same-currency historical PO prices. A low observed price is a sourcing candidate only; it is not a capacity, quality, availability, landed-cost or delivery guarantee. No purchase order is created.",
            "scope": "organization",
        }
