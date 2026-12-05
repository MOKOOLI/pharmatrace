"""Commercial customer orders and outbound distribution workflows."""
from __future__ import annotations

import secrets
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date

from .business import BusinessCore, BusinessError, _identifier, _positive_quantity
from .security import require

SALES_SCHEMA = """
CREATE TABLE IF NOT EXISTS customers (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL REFERENCES organizations(id),
    legal_name TEXT NOT NULL,
    customer_type TEXT NOT NULL CHECK (customer_type IN ('wholesaler','pharmacy','hospital','clinic','retailer','other')),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0,1)),
    created_at REAL NOT NULL,
    UNIQUE(id, org_id)
);
CREATE TABLE IF NOT EXISTS sales_orders (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL REFERENCES organizations(id),
    customer_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft'
      CHECK (status IN ('draft','approved','partially_fulfilled','fulfilled','cancelled')),
    currency TEXT NOT NULL DEFAULT 'EUR',
    created_by TEXT NOT NULL,
    approved_by TEXT,
    created_at REAL NOT NULL,
    approved_at REAL,
    UNIQUE(id, org_id),
    FOREIGN KEY(customer_id, org_id) REFERENCES customers(id, org_id)
);
CREATE TABLE IF NOT EXISTS sales_order_lines (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    sales_order_id TEXT NOT NULL,
    product_id TEXT NOT NULL,
    ordered_quantity INTEGER NOT NULL CHECK (ordered_quantity > 0),
    fulfilled_quantity INTEGER NOT NULL DEFAULT 0
      CHECK (fulfilled_quantity >= 0 AND fulfilled_quantity <= ordered_quantity),
    unit_price_minor INTEGER NOT NULL CHECK (unit_price_minor >= 0),
    FOREIGN KEY(sales_order_id, org_id) REFERENCES sales_orders(id, org_id),
    FOREIGN KEY(product_id, org_id) REFERENCES business_products(id, org_id),
    UNIQUE(id, org_id)
);
CREATE TABLE IF NOT EXISTS sales_fulfillments (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    sales_order_id TEXT NOT NULL,
    warehouse_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    fulfilled_by TEXT NOT NULL,
    fulfilled_at REAL NOT NULL,
    UNIQUE(org_id, idempotency_key),
    FOREIGN KEY(sales_order_id, org_id) REFERENCES sales_orders(id, org_id),
    FOREIGN KEY(warehouse_id, org_id) REFERENCES warehouses(id, org_id)
);
CREATE TABLE IF NOT EXISTS sales_fulfillment_lines (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    fulfillment_id TEXT NOT NULL,
    sales_order_line_id TEXT NOT NULL,
    batch_id TEXT NOT NULL,
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    movement_id INTEGER NOT NULL,
    FOREIGN KEY(fulfillment_id) REFERENCES sales_fulfillments(id),
    FOREIGN KEY(sales_order_line_id, org_id) REFERENCES sales_order_lines(id, org_id),
    FOREIGN KEY(batch_id, org_id) REFERENCES batches(id, org_id),
    FOREIGN KEY(movement_id) REFERENCES inventory_movements(id)
);
CREATE INDEX IF NOT EXISTS idx_sales_orders_customer ON sales_orders(org_id, customer_id, status);
CREATE INDEX IF NOT EXISTS idx_sales_lines_order ON sales_order_lines(org_id, sales_order_id);
CREATE INDEX IF NOT EXISTS idx_sales_fulfillments_order ON sales_fulfillments(org_id, sales_order_id, fulfilled_at);
CREATE TABLE IF NOT EXISTS sales_fulfillment_cost_allocations (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    fulfillment_line_id TEXT NOT NULL,
    cost_layer_id TEXT,
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    unit_cost_minor INTEGER,
    currency TEXT,
    allocated_at REAL NOT NULL,
    FOREIGN KEY(cost_layer_id, org_id) REFERENCES inventory_cost_layers(id, org_id)
);
CREATE INDEX IF NOT EXISTS idx_cost_allocations_line
    ON sales_fulfillment_cost_allocations(org_id, fulfillment_line_id);
CREATE TABLE IF NOT EXISTS sales_fulfillment_cost_amounts (
    allocation_id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    cost_total_minor INTEGER NOT NULL CHECK (cost_total_minor >= 0),
    FOREIGN KEY(allocation_id) REFERENCES sales_fulfillment_cost_allocations(id),
    FOREIGN KEY(org_id) REFERENCES organizations(id)
);

"""


class SalesCore:
    def __init__(self, conn: sqlite3.Connection, ledger, inventory: BusinessCore):
        self.conn = conn
        self.ledger = ledger
        self.inventory = inventory
        self.conn.executescript(SALES_SCHEMA)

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

    def register_customer(self, claims: dict, org_id: str, customer_id: str,
                          legal_name: str, customer_type: str = "pharmacy") -> None:
        org_id = self._tenant(claims, org_id, "sales:manage")
        customer_id = _identifier(customer_id, "customer id")
        if not isinstance(legal_name, str) or not legal_name.strip() or len(legal_name.strip()) > 200:
            raise BusinessError("customer legal name is required (max 200 characters)")
        if customer_type not in {"wholesaler", "pharmacy", "hospital", "clinic", "retailer", "other"}:
            raise BusinessError("unsupported customer type")
        with self._transaction():
            self.conn.execute(
                "INSERT INTO customers(id,org_id,legal_name,customer_type,created_at) VALUES(?,?,?,?,?)",
                (customer_id, org_id, legal_name.strip(), customer_type, time.time()),
            )
            self.ledger.append(claims["sub"], "sales.customer.create", customer_id,
                               {"org": org_id, "customer_type": customer_type})

    def create_sales_order(self, claims: dict, org_id: str, order_id: str,
                           customer_id: str, lines: list[dict], currency: str = "EUR") -> None:
        org_id = self._tenant(claims, org_id, "sales:manage")
        order_id = _identifier(order_id, "sales order id")
        customer_id = _identifier(customer_id, "customer id")
        if currency not in {"EUR", "USD", "GBP", "IRR", "AED"}:
            raise BusinessError("unsupported sales order currency")
        if not isinstance(lines, list) or not 1 <= len(lines) <= 200:
            raise BusinessError("sales order must contain 1 to 200 lines")
        normalized = []
        for line in lines:
            if not isinstance(line, dict):
                raise BusinessError("invalid sales order line")
            product_id = _identifier(line.get("product_id"), "product id")
            quantity = _positive_quantity(line.get("quantity"))
            price = line.get("unit_price_minor")
            if isinstance(price, bool) or not isinstance(price, int) or not 0 <= price <= 10**12:
                raise BusinessError("unit_price_minor must be a non-negative integer")
            normalized.append((secrets.token_hex(12), product_id, quantity, price))
        with self._transaction():
            customer = self.conn.execute(
                "SELECT active FROM customers WHERE id=? AND org_id=?", (customer_id, org_id)
            ).fetchone()
            if not customer or not customer[0]:
                raise BusinessError("active customer required")
            self.conn.execute(
                "INSERT INTO sales_orders(id,org_id,customer_id,currency,created_by,created_at) VALUES(?,?,?,?,?,?)",
                (order_id, org_id, customer_id, currency, claims["sub"], time.time()),
            )
            for line_id, product_id, quantity, price in normalized:
                self.conn.execute(
                    "INSERT INTO sales_order_lines(id,org_id,sales_order_id,product_id,ordered_quantity,unit_price_minor) VALUES(?,?,?,?,?,?)",
                    (line_id, org_id, order_id, product_id, quantity, price),
                )
            self.ledger.append(claims["sub"], "sales.order.create", order_id,
                               {"org": org_id, "customer": customer_id,
                                "line_count": len(normalized), "currency": currency})

    def approve_sales_order(self, claims: dict, org_id: str, order_id: str) -> None:
        org_id = self._tenant(claims, org_id, "sales:approve")
        order_id = _identifier(order_id, "sales order id")
        with self._transaction():
            row = self.conn.execute(
                "SELECT status,created_by,customer_id FROM sales_orders WHERE id=? AND org_id=?",
                (order_id, org_id),
            ).fetchone()
            if not row:
                raise BusinessError("unknown sales order")
            if row[0] != "draft":
                raise BusinessError("only draft sales orders can be approved")
            if row[1] == claims["sub"]:
                raise BusinessError("sales order creator cannot approve their own order")
            customer = self.conn.execute(
                "SELECT active FROM customers WHERE id=? AND org_id=?", (row[2], org_id)
            ).fetchone()
            if not customer or not customer[0]:
                raise BusinessError("customer is not active")
            has_credit_terms = self.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='customer_credit_terms'"
            ).fetchone()
            if has_credit_terms:
                terms = self.conn.execute(
                    """SELECT credit_limit_minor,currency FROM customer_credit_terms
                       WHERE org_id=? AND customer_id=?""", (org_id, row[2])
                ).fetchone()
                if terms:
                    order_currency = self.conn.execute(
                        "SELECT currency FROM sales_orders WHERE id=? AND org_id=?",
                        (order_id, org_id),
                    ).fetchone()[0]
                    if order_currency != terms[1]:
                        raise BusinessError("sales order currency does not match customer credit currency")
                    receivables = self.conn.execute(
                        """SELECT COALESCE(SUM(subtotal_minor-paid_minor),0)
                           FROM ar_invoices WHERE org_id=? AND customer_id=? AND currency=?
                             AND status IN ('open','partially_paid')""",
                        (org_id, row[2], terms[1]),
                    ).fetchone()[0]
                    open_orders = self.conn.execute(
                        """SELECT COALESCE(SUM(sol.ordered_quantity*sol.unit_price_minor),0)
                           FROM sales_orders so JOIN sales_order_lines sol
                             ON sol.sales_order_id=so.id AND sol.org_id=so.org_id
                           WHERE so.org_id=? AND so.customer_id=? AND so.currency=?
                             AND so.status IN ('approved','partially_fulfilled')
                             AND NOT EXISTS (
                               SELECT 1 FROM ar_invoices i
                               WHERE i.org_id=so.org_id AND i.sales_order_id=so.id
                             )""",
                        (org_id, row[2], terms[1]),
                    ).fetchone()[0]
                    current_order_value = self.conn.execute(
                        """SELECT COALESCE(SUM(ordered_quantity*unit_price_minor),0)
                           FROM sales_order_lines WHERE org_id=? AND sales_order_id=?""",
                        (org_id, order_id),
                    ).fetchone()[0]
                    if receivables + open_orders + current_order_value > terms[0]:
                        raise BusinessError("customer credit limit would be exceeded")
            self.conn.execute(
                "UPDATE sales_orders SET status='approved',approved_by=?,approved_at=? WHERE id=? AND org_id=?",
                (claims["sub"], time.time(), order_id, org_id),
            )
            self.ledger.append(claims["sub"], "sales.order.approve", order_id,
                               {"org": org_id, "customer": row[2]})

    def fulfill_sales_order(self, claims: dict, org_id: str, order_id: str,
                            warehouse_id: str, idempotency_key: str) -> str:
        org_id = self._tenant(claims, org_id, "sales:fulfill")
        order_id = _identifier(order_id, "sales order id")
        warehouse_id = _identifier(warehouse_id, "warehouse id")
        idempotency_key = _identifier(idempotency_key, "idempotency key")
        with self._transaction():
            prior = self.conn.execute(
                """SELECT id,sales_order_id,warehouse_id FROM sales_fulfillments
                   WHERE org_id=? AND idempotency_key=?""",
                (org_id, idempotency_key),
            ).fetchone()
            if prior:
                if (prior[1], prior[2]) != (order_id, warehouse_id):
                    raise BusinessError("idempotency key was already used for a different fulfilment")
                return prior[0]
            order = self.conn.execute(
                "SELECT status FROM sales_orders WHERE id=? AND org_id=?", (order_id, org_id)
            ).fetchone()
            if not order or order[0] not in {"approved", "partially_fulfilled"}:
                raise BusinessError("sales order is not open for fulfilment")
            warehouse = self.conn.execute(
                "SELECT active FROM warehouses WHERE id=? AND org_id=?", (warehouse_id, org_id)
            ).fetchone()
            if not warehouse or not warehouse[0]:
                raise BusinessError("active dispatch warehouse required")
            lines = self.conn.execute(
                "SELECT id,product_id,ordered_quantity,fulfilled_quantity FROM sales_order_lines WHERE sales_order_id=? AND org_id=? ORDER BY id",
                (order_id, org_id),
            ).fetchall()
            outstanding = [(r[0], r[1], r[2] - r[3]) for r in lines if r[2] > r[3]]
            if not outstanding:
                raise BusinessError("sales order has no outstanding quantities")
            allocations = []
            planned_available = {}
            today = date.today().isoformat()
            for line_id, product_id, remaining in outstanding:
                stock = self.conn.execute(
                    """SELECT ib.batch_id,ib.on_hand,ib.reserved
                       FROM inventory_balances ib
                       JOIN batches b ON b.id=ib.batch_id AND b.org_id=ib.org_id
                       WHERE ib.org_id=? AND ib.warehouse_id=? AND b.product_id=?
                         AND b.status='released' AND b.expiry>=? AND ib.on_hand>ib.reserved
                       ORDER BY b.expiry,b.id""",
                    (org_id, warehouse_id, product_id, today),
                ).fetchall()
                for batch_id, on_hand, reserved in stock:
                    batch_key = (warehouse_id, batch_id)
                    if batch_key not in planned_available:
                        planned_available[batch_key] = on_hand - reserved
                    take = min(remaining, planned_available[batch_key])
                    if take:
                        allocations.append((line_id, batch_id, take))
                        planned_available[batch_key] -= take
                        remaining -= take
                    if remaining == 0:
                        break
                if remaining:
                    raise BusinessError("insufficient available released stock to fulfil sales order")
            fulfillment_id = secrets.token_hex(16)
            self.conn.execute(
                "INSERT INTO sales_fulfillments(id,org_id,sales_order_id,warehouse_id,idempotency_key,fulfilled_by,fulfilled_at) VALUES(?,?,?,?,?,?,?)",
                (fulfillment_id, org_id, order_id, warehouse_id, idempotency_key, claims["sub"], time.time()),
            )
            fulfilled_by_line = {}
            for line_id, batch_id, quantity in allocations:
                movement_id = self.inventory._post_movement(
                    claims, org_id, warehouse_id, batch_id, "dispatch", quantity,
                    "sales-order:" + order_id, "sf-" + secrets.token_hex(24),
                )
                fulfillment_line_id = secrets.token_hex(12)
                self.conn.execute(
                    "INSERT INTO sales_fulfillment_lines(id,org_id,fulfillment_id,sales_order_line_id,batch_id,quantity,movement_id) VALUES(?,?,?,?,?,?,?)",
                    (fulfillment_line_id, org_id, fulfillment_id, line_id, batch_id, quantity, movement_id),
                )
                cost_layers = self.conn.execute(
                    """SELECT id,quantity,remaining_quantity,unit_cost_minor,currency
                       FROM inventory_cost_layers
                       WHERE org_id=? AND warehouse_id=? AND batch_id=? AND remaining_quantity>0
                       ORDER BY created_at,rowid""",
                    (org_id, warehouse_id, batch_id),
                ).fetchall()
                cost_remaining = quantity
                for layer_id, layer_quantity, layer_remaining, unit_cost, cost_currency in cost_layers:
                    if cost_remaining == 0:
                        break
                    take_cost = min(cost_remaining, layer_remaining)
                    consumed_before = layer_quantity - layer_remaining
                    landed_total = self.conn.execute(
                        """SELECT COALESCE(SUM(amount_minor),0) FROM landed_cost_adjustments
                           WHERE org_id=? AND cost_layer_id=?""",
                        (org_id, layer_id),
                    ).fetchone()[0]
                    landed_before = (landed_total * consumed_before) // layer_quantity
                    landed_after = (landed_total * (consumed_before + take_cost)) // layer_quantity
                    cost_total_minor = take_cost * unit_cost + landed_after - landed_before
                    self.conn.execute(
                        "UPDATE inventory_cost_layers SET remaining_quantity=remaining_quantity-? WHERE id=? AND org_id=?",
                        (take_cost, layer_id, org_id),
                    )
                    allocation_id = secrets.token_hex(12)
                    self.conn.execute(
                        """INSERT INTO sales_fulfillment_cost_allocations
                           (id,org_id,fulfillment_line_id,cost_layer_id,quantity,
                            unit_cost_minor,currency,allocated_at)
                           VALUES(?,?,?,?,?,?,?,?)""",
                        (allocation_id, org_id, fulfillment_line_id,
                         layer_id, take_cost, unit_cost, cost_currency, time.time()),
                    )
                    self.conn.execute(
                        """INSERT INTO sales_fulfillment_cost_amounts
                           (allocation_id,org_id,cost_total_minor) VALUES(?,?,?)""",
                        (allocation_id, org_id, cost_total_minor),
                    )
                    cost_remaining -= take_cost
                if cost_remaining:
                    self.conn.execute(
                        """INSERT INTO sales_fulfillment_cost_allocations
                           (id,org_id,fulfillment_line_id,cost_layer_id,quantity,
                            unit_cost_minor,currency,allocated_at)
                           VALUES(?,?,?,NULL,?,NULL,NULL,?)""",
                        (secrets.token_hex(12), org_id, fulfillment_line_id,
                         cost_remaining, time.time()),
                    )
                fulfilled_by_line[line_id] = fulfilled_by_line.get(line_id, 0) + quantity
            for line_id, quantity in fulfilled_by_line.items():
                self.conn.execute(
                    "UPDATE sales_order_lines SET fulfilled_quantity=fulfilled_quantity+? WHERE id=? AND org_id=?",
                    (quantity, line_id, org_id),
                )
            remaining_count = self.conn.execute(
                "SELECT COUNT(*) FROM sales_order_lines WHERE sales_order_id=? AND org_id=? AND fulfilled_quantity<ordered_quantity",
                (order_id, org_id),
            ).fetchone()[0]
            new_status = "partially_fulfilled" if remaining_count else "fulfilled"
            self.conn.execute(
                "UPDATE sales_orders SET status=? WHERE id=? AND org_id=?", (new_status, order_id, org_id)
            )
            self.ledger.append(claims["sub"], "sales.order.fulfil", fulfillment_id,
                               {"org": org_id, "sales_order": order_id, "warehouse": warehouse_id,
                                "allocation_count": len(allocations), "status": new_status,
                                "idempotency_key": idempotency_key})
            return fulfillment_id

    def sales_order(self, claims: dict, org_id: str, order_id: str) -> dict:
        org_id = self._tenant(claims, org_id, "sales:read")
        order_id = _identifier(order_id, "sales order id")
        order = self.conn.execute(
            "SELECT id,customer_id,status,currency,created_by,approved_by,created_at,approved_at FROM sales_orders WHERE id=? AND org_id=?",
            (order_id, org_id),
        ).fetchone()
        if not order:
            raise BusinessError("unknown sales order")
        lines = self.conn.execute(
            "SELECT id,product_id,ordered_quantity,fulfilled_quantity,unit_price_minor FROM sales_order_lines WHERE sales_order_id=? AND org_id=? ORDER BY id",
            (order_id, org_id),
        ).fetchall()
        fulfillment_rows = self.conn.execute(
            """SELECT sf.id,sfl.sales_order_line_id,sfl.batch_id,sfl.quantity,sf.fulfilled_at
               FROM sales_fulfillments sf JOIN sales_fulfillment_lines sfl ON sfl.fulfillment_id=sf.id
               WHERE sf.sales_order_id=? AND sf.org_id=? ORDER BY sf.fulfilled_at,sfl.rowid""",
            (order_id, org_id),
        ).fetchall()
        return {
            "id": order[0], "customer_id": order[1], "status": order[2], "currency": order[3],
            "created_by": order[4], "approved_by": order[5], "created_at": order[6], "approved_at": order[7],
            "lines": [{"id": r[0], "product_id": r[1], "ordered_quantity": r[2],
                       "fulfilled_quantity": r[3], "unit_price_minor": r[4]} for r in lines],
            "fulfillments": [{"id": r[0], "sales_order_line_id": r[1], "batch_id": r[2],
                              "quantity": r[3], "fulfilled_at": r[4]} for r in fulfillment_rows],
        }


    def active_product_catalog(self, claims: dict, org_id: str) -> list[dict]:
        """Return active organization products for authorized sales order entry."""
        org_id = self._tenant(claims, org_id, "sales:manage")
        rows = self.conn.execute(
            """SELECT id,gtin,name,strength,dosage_form,manufacturer_name
               FROM business_products
               WHERE org_id=? AND active=1
               ORDER BY name COLLATE NOCASE,id LIMIT 1000""",
            (org_id,),
        ).fetchall()
        return [
            {"product_id": row[0], "gtin": row[1], "name": row[2],
             "strength": row[3], "dosage_form": row[4],
             "manufacturer_name": row[5]}
            for row in rows
        ]

    def command_center(self, claims: dict, org_id: str) -> dict:
        """Read-only tenant-scoped sales snapshot; revenue is fulfilled value, not cash collected."""
        org_id = self._tenant(claims, org_id, "sales:read")
        customer_counts = self.conn.execute(
            """SELECT COUNT(*),SUM(CASE WHEN active=1 THEN 1 ELSE 0 END)
               FROM customers WHERE org_id=?""", (org_id,)
        ).fetchone()
        status_rows = self.conn.execute(
            """SELECT status,COUNT(*) FROM sales_orders
               WHERE org_id=? GROUP BY status ORDER BY status""", (org_id,)
        ).fetchall()
        currency_rows = self.conn.execute(
            """SELECT so.currency,
                      COALESCE(SUM(sol.fulfilled_quantity*sol.unit_price_minor),0),
                      COALESCE(SUM(sol.ordered_quantity*sol.unit_price_minor),0)
               FROM sales_orders so
               JOIN sales_order_lines sol
                 ON sol.sales_order_id=so.id AND sol.org_id=so.org_id
               WHERE so.org_id=? AND so.status!='cancelled'
               GROUP BY so.currency ORDER BY so.currency""", (org_id,)
        ).fetchall()
        customer_rows = self.conn.execute(
            """SELECT id,legal_name,customer_type,active
               FROM customers WHERE org_id=? ORDER BY legal_name COLLATE NOCASE,id LIMIT 500""",
            (org_id,),
        ).fetchall()
        recent = self.conn.execute(
            """SELECT so.id,c.id,c.legal_name,so.status,so.currency,so.created_at,
                      COALESCE(SUM(sol.ordered_quantity*sol.unit_price_minor),0),
                      COALESCE(SUM(sol.fulfilled_quantity*sol.unit_price_minor),0),
                      COALESCE(SUM(sol.ordered_quantity),0),
                      COALESCE(SUM(sol.fulfilled_quantity),0)
               FROM sales_orders so
               JOIN customers c ON c.id=so.customer_id AND c.org_id=so.org_id
               LEFT JOIN sales_order_lines sol
                 ON sol.sales_order_id=so.id AND sol.org_id=so.org_id
               WHERE so.org_id=?
               GROUP BY so.id,c.id,c.legal_name,so.status,so.currency,so.created_at
               ORDER BY so.created_at DESC,so.id DESC LIMIT 50""", (org_id,)
        ).fetchall()
        return {
            "customer_count": customer_counts[0] or 0,
            "active_customer_count": customer_counts[1] or 0,
            "order_count": sum(row[1] for row in status_rows),
            "customers": [
                {"customer_id": row[0], "legal_name": row[1],
                 "customer_type": row[2], "active": bool(row[3])}
                for row in customer_rows
            ],
            "orders_by_status": {row[0]: row[1] for row in status_rows},
            "sales_by_currency": [
                {"currency": row[0], "fulfilled_revenue_minor": row[1],
                 "ordered_value_minor": row[2]} for row in currency_rows
            ],
            "recent_orders": [
                {"order_id": row[0], "customer_id": row[1], "customer_name": row[2],
                 "status": row[3], "currency": row[4], "created_at": row[5],
                 "ordered_value_minor": row[6], "fulfilled_revenue_minor": row[7],
                 "ordered_units": row[8], "fulfilled_units": row[9]}
                for row in recent
            ],
            "revenue_definition": "fulfilled units multiplied by sales-order line price; not invoices paid or cash collected",
        }
