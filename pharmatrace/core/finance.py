"""Commercial credit, receivables and payment allocation.

This is an operational AR subledger, not a statutory accounting or tax engine.
"""
from __future__ import annotations

import secrets
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime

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
            due_date = (date.today()).fromordinal(date.today().toordinal() + terms_days).isoformat()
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
