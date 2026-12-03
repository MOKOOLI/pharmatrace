"""Tenant-scoped pharmaceutical business operations.

This module is deliberately separate from the legacy traceability service while the
commercial data model is introduced. All quantities are integer saleable units.
Every write is atomic, tenant-scoped, idempotent when a key is supplied, and
recorded in the existing tamper-evident ledger.
"""
from __future__ import annotations

import re
import secrets
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta

from .identifiers import is_valid_gtin
from .security import AuthError, require

BUSINESS_SCHEMA = """
CREATE TABLE IF NOT EXISTS organizations (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('manufacturer','distributor','pharmacy','hospital','logistics','importer','other')),
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','suspended')),
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS sites (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL REFERENCES organizations(id),
    code TEXT NOT NULL,
    name TEXT NOT NULL,
    site_type TEXT NOT NULL DEFAULT 'facility',
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0,1)),
    UNIQUE(org_id, code),
    UNIQUE(id, org_id)
);
CREATE TABLE IF NOT EXISTS warehouses (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL REFERENCES organizations(id),
    site_id TEXT NOT NULL,
    code TEXT NOT NULL,
    name TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0,1)),
    UNIQUE(org_id, code),
    UNIQUE(id, org_id),
    FOREIGN KEY(site_id, org_id) REFERENCES sites(id, org_id)
);
CREATE TABLE IF NOT EXISTS business_products (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL REFERENCES organizations(id),
    gtin TEXT NOT NULL,
    name TEXT NOT NULL,
    strength TEXT,
    dosage_form TEXT,
    manufacturer_name TEXT,
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0,1)),
    created_at REAL NOT NULL,
    UNIQUE(org_id, gtin),
    UNIQUE(id, org_id)
);
CREATE TABLE IF NOT EXISTS batches (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL REFERENCES organizations(id),
    product_id TEXT NOT NULL,
    lot TEXT NOT NULL,
    expiry TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'released' CHECK (status IN ('quarantine','released','recalled','blocked','expired')),
    created_at REAL NOT NULL,
    UNIQUE(org_id, product_id, lot),
    UNIQUE(id, org_id),
    FOREIGN KEY(product_id, org_id) REFERENCES business_products(id, org_id)
);
CREATE TABLE IF NOT EXISTS inventory_balances (
    org_id TEXT NOT NULL,
    warehouse_id TEXT NOT NULL,
    batch_id TEXT NOT NULL,
    on_hand INTEGER NOT NULL DEFAULT 0 CHECK (on_hand >= 0),
    reserved INTEGER NOT NULL DEFAULT 0 CHECK (reserved >= 0 AND reserved <= on_hand),
    updated_at REAL NOT NULL,
    PRIMARY KEY(org_id, warehouse_id, batch_id),
    FOREIGN KEY(warehouse_id, org_id) REFERENCES warehouses(id, org_id),
    FOREIGN KEY(batch_id, org_id) REFERENCES batches(id, org_id)
);
CREATE TABLE IF NOT EXISTS inventory_movements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id TEXT NOT NULL REFERENCES organizations(id),
    warehouse_id TEXT NOT NULL,
    batch_id TEXT NOT NULL,
    movement_type TEXT NOT NULL CHECK (movement_type IN ('receipt','dispatch','adjustment_in','adjustment_out')),
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    reference TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    occurred_at REAL NOT NULL,
    UNIQUE(org_id, idempotency_key),
    FOREIGN KEY(warehouse_id, org_id) REFERENCES warehouses(id, org_id),
    FOREIGN KEY(batch_id, org_id) REFERENCES batches(id, org_id)
);
CREATE TABLE IF NOT EXISTS suppliers (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL REFERENCES organizations(id),
    legal_name TEXT NOT NULL,
    license_ref TEXT,
    qualification_status TEXT NOT NULL DEFAULT 'pending'
      CHECK (qualification_status IN ('pending','approved','suspended','rejected')),
    created_at REAL NOT NULL,
    UNIQUE(id, org_id)
);
CREATE TABLE IF NOT EXISTS purchase_orders (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL REFERENCES organizations(id),
    supplier_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft'
      CHECK (status IN ('draft','approved','partially_received','received','cancelled')),
    currency TEXT NOT NULL DEFAULT 'EUR',
    created_by TEXT NOT NULL,
    approved_by TEXT,
    created_at REAL NOT NULL,
    approved_at REAL,
    UNIQUE(id, org_id),
    FOREIGN KEY(supplier_id, org_id) REFERENCES suppliers(id, org_id)
);
CREATE TABLE IF NOT EXISTS purchase_order_lines (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    purchase_order_id TEXT NOT NULL,
    product_id TEXT NOT NULL,
    ordered_quantity INTEGER NOT NULL CHECK (ordered_quantity > 0),
    received_quantity INTEGER NOT NULL DEFAULT 0 CHECK (received_quantity >= 0 AND received_quantity <= ordered_quantity),
    unit_price_minor INTEGER NOT NULL CHECK (unit_price_minor >= 0),
    FOREIGN KEY(purchase_order_id, org_id) REFERENCES purchase_orders(id, org_id),
    FOREIGN KEY(product_id, org_id) REFERENCES business_products(id, org_id),
    UNIQUE(id, org_id)
);
CREATE TABLE IF NOT EXISTS goods_receipts (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    purchase_order_id TEXT NOT NULL,
    line_id TEXT NOT NULL,
    batch_id TEXT NOT NULL,
    warehouse_id TEXT NOT NULL,
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    idempotency_key TEXT NOT NULL,
    received_by TEXT NOT NULL,
    received_at REAL NOT NULL,
    UNIQUE(org_id, idempotency_key),
    FOREIGN KEY(purchase_order_id, org_id) REFERENCES purchase_orders(id, org_id),
    FOREIGN KEY(line_id, org_id) REFERENCES purchase_order_lines(id, org_id),
    FOREIGN KEY(batch_id, org_id) REFERENCES batches(id, org_id),
    FOREIGN KEY(warehouse_id, org_id) REFERENCES warehouses(id, org_id)
);
CREATE INDEX IF NOT EXISTS idx_purchase_orders_supplier ON purchase_orders(org_id, supplier_id, status);
CREATE INDEX IF NOT EXISTS idx_goods_receipts_po ON goods_receipts(org_id, purchase_order_id, received_at);
CREATE TABLE IF NOT EXISTS inventory_cost_layers (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    goods_receipt_id TEXT NOT NULL,
    warehouse_id TEXT NOT NULL,
    batch_id TEXT NOT NULL,
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    remaining_quantity INTEGER NOT NULL CHECK (remaining_quantity >= 0 AND remaining_quantity <= quantity),
    unit_cost_minor INTEGER NOT NULL CHECK (unit_cost_minor >= 0),
    currency TEXT NOT NULL,
    created_at REAL NOT NULL,
    UNIQUE(org_id, goods_receipt_id),
    UNIQUE(id, org_id),
    FOREIGN KEY(goods_receipt_id) REFERENCES goods_receipts(id),
    FOREIGN KEY(warehouse_id, org_id) REFERENCES warehouses(id, org_id),
    FOREIGN KEY(batch_id, org_id) REFERENCES batches(id, org_id)
);
CREATE INDEX IF NOT EXISTS idx_cost_layers_stock
    ON inventory_cost_layers(org_id, warehouse_id, batch_id, created_at, id);

CREATE INDEX IF NOT EXISTS idx_batches_expiry ON batches(org_id, expiry, status);
CREATE INDEX IF NOT EXISTS idx_inventory_org_warehouse ON inventory_balances(org_id, warehouse_id);
CREATE INDEX IF NOT EXISTS idx_movements_org_time ON inventory_movements(org_id, occurred_at);
CREATE TABLE IF NOT EXISTS procurement_rfqs (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL REFERENCES organizations(id),
    product_id TEXT NOT NULL,
    requested_quantity INTEGER NOT NULL CHECK (requested_quantity > 0),
    currency TEXT NOT NULL,
    closing_date TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','awarded','closed','cancelled')),
    created_by TEXT NOT NULL,
    created_at REAL NOT NULL,
    awarded_quote_id TEXT,
    purchase_order_id TEXT,
    UNIQUE(id, org_id),
    FOREIGN KEY(product_id, org_id) REFERENCES business_products(id, org_id)
);
CREATE TABLE IF NOT EXISTS procurement_rfq_invitations (
    rfq_id TEXT NOT NULL,
    org_id TEXT NOT NULL,
    supplier_id TEXT NOT NULL,
    invited_at REAL NOT NULL,
    PRIMARY KEY(rfq_id, supplier_id),
    FOREIGN KEY(rfq_id, org_id) REFERENCES procurement_rfqs(id, org_id),
    FOREIGN KEY(supplier_id, org_id) REFERENCES suppliers(id, org_id)
);
CREATE TABLE IF NOT EXISTS procurement_rfq_quotes (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    rfq_id TEXT NOT NULL,
    supplier_id TEXT NOT NULL,
    unit_price_minor INTEGER NOT NULL CHECK (unit_price_minor >= 0),
    currency TEXT NOT NULL,
    minimum_order_quantity INTEGER NOT NULL CHECK (minimum_order_quantity > 0),
    lead_time_days INTEGER NOT NULL CHECK (lead_time_days BETWEEN 1 AND 730),
    valid_until TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    submitted_by TEXT NOT NULL,
    submitted_at REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'submitted' CHECK (status IN ('submitted','selected','not_selected')),
    UNIQUE(rfq_id, supplier_id),
    UNIQUE(id, org_id),
    FOREIGN KEY(rfq_id, org_id) REFERENCES procurement_rfqs(id, org_id),
    FOREIGN KEY(supplier_id, org_id) REFERENCES suppliers(id, org_id)
);
CREATE INDEX IF NOT EXISTS idx_procurement_rfqs_org_status
    ON procurement_rfqs(org_id, status, created_at);
CREATE INDEX IF NOT EXISTS idx_procurement_rfq_quotes_rfq
    ON procurement_rfq_quotes(org_id, rfq_id, status);
"""

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")


class BusinessError(Exception):
    """A valid request that violates a business rule."""


def _identifier(value: str, label: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise BusinessError(f"invalid {label}")
    return value


def _positive_quantity(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0 or value > 1_000_000:
        raise BusinessError("quantity must be an integer between 1 and 1000000")
    return value


def _expiry(value: str) -> str:
    try:
        parsed = date.fromisoformat(value)
    except (TypeError, ValueError):
        raise BusinessError("expiry must be a valid ISO date (YYYY-MM-DD)")
    if parsed.isoformat() != value:
        raise BusinessError("expiry must use YYYY-MM-DD format")
    return value


class BusinessCore:
    def __init__(self, conn: sqlite3.Connection, ledger):
        self.conn = conn
        self.ledger = ledger
        self.conn.executescript(BUSINESS_SCHEMA)
        purchase_order_columns = {
            row[1] for row in self.conn.execute("PRAGMA table_info(purchase_orders)")
        }
        if "expected_delivery_date" not in purchase_order_columns:
            self.conn.execute("ALTER TABLE purchase_orders ADD COLUMN expected_delivery_date TEXT")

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
            raise AuthError("cross-organization access denied")
        row = self.conn.execute("SELECT status FROM organizations WHERE id=?", (org_id,)).fetchone()
        if not row:
            raise BusinessError("unknown organization")
        if row[0] != "active":
            raise BusinessError("organization is suspended")
        return org_id

    def provision_organization(self, org_id: str, name: str, kind: str) -> None:
        """Trusted provisioning hook; do not expose as a public self-service endpoint."""
        org_id = _identifier(org_id, "organization id")
        if kind not in {"manufacturer", "distributor", "pharmacy", "hospital", "logistics", "importer", "other"}:
            raise BusinessError("unsupported organization type")
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 160:
            raise BusinessError("organization name is required (max 160 characters)")
        with self._transaction():
            self.conn.execute(
                "INSERT INTO organizations(id,name,kind,created_at) VALUES(?,?,?,?)",
                (org_id, name.strip(), kind, time.time()),
            )


    def register_supplier(self, claims: dict, org_id: str, supplier_id: str,
                          legal_name: str, license_ref: str | None = None) -> None:
        org_id = self._tenant(claims, org_id, "supplier:manage")
        supplier_id = _identifier(supplier_id, "supplier id")
        if not isinstance(legal_name, str) or not legal_name.strip() or len(legal_name.strip()) > 200:
            raise BusinessError("supplier legal name is required (max 200 characters)")
        if license_ref is not None and (not isinstance(license_ref, str) or len(license_ref) > 120):
            raise BusinessError("supplier license reference must be at most 120 characters")
        with self._transaction():
            self.conn.execute(
                """INSERT INTO suppliers(id,org_id,legal_name,license_ref,created_at)
                   VALUES(?,?,?,?,?)""",
                (supplier_id, org_id, legal_name.strip(), license_ref, time.time()),
            )
            self.ledger.append(claims["sub"], "supplier.register", supplier_id,
                               {"org": org_id, "license_ref": license_ref, "status": "pending"})

    def qualify_supplier(self, claims: dict, org_id: str, supplier_id: str, status: str) -> None:
        org_id = self._tenant(claims, org_id, "supplier:qualify")
        supplier_id = _identifier(supplier_id, "supplier id")
        if status not in {"approved", "suspended", "rejected"}:
            raise BusinessError("invalid supplier qualification status")
        with self._transaction():
            row = self.conn.execute(
                "SELECT qualification_status FROM suppliers WHERE id=? AND org_id=?",
                (supplier_id, org_id),
            ).fetchone()
            if not row:
                raise BusinessError("unknown supplier")
            self.conn.execute(
                "UPDATE suppliers SET qualification_status=? WHERE id=? AND org_id=?",
                (status, supplier_id, org_id),
            )
            self.ledger.append(claims["sub"], "supplier.qualification", supplier_id,
                               {"org": org_id, "from": row[0], "to": status})

    def create_purchase_order(self, claims: dict, org_id: str, order_id: str,
                              supplier_id: str, lines: list[dict], currency: str = "EUR",
                              expected_delivery_date: str | None = None) -> None:
        org_id = self._tenant(claims, org_id, "procurement:manage")
        order_id, supplier_id = _identifier(order_id, "purchase order id"), _identifier(supplier_id, "supplier id")
        if currency not in {"EUR", "USD", "GBP", "IRR", "AED"}:
            raise BusinessError("unsupported purchase order currency")
        if expected_delivery_date is not None:
            try:
                parsed_delivery_date = date.fromisoformat(expected_delivery_date)
            except (TypeError, ValueError):
                raise BusinessError("expected_delivery_date must be a valid ISO date (YYYY-MM-DD)")
            if parsed_delivery_date.isoformat() != expected_delivery_date:
                raise BusinessError("expected_delivery_date must use YYYY-MM-DD format")
        if not isinstance(lines, list) or not 1 <= len(lines) <= 200:
            raise BusinessError("purchase order must contain 1 to 200 lines")
        normalized = []
        for line in lines:
            if not isinstance(line, dict):
                raise BusinessError("invalid purchase order line")
            product_id = _identifier(line.get("product_id"), "product id")
            quantity = _positive_quantity(line.get("quantity"))
            price = line.get("unit_price_minor")
            if isinstance(price, bool) or not isinstance(price, int) or price < 0 or price > 10**12:
                raise BusinessError("unit_price_minor must be a non-negative integer")
            normalized.append((secrets.token_hex(12), product_id, quantity, price))
        with self._transaction():
            supplier = self.conn.execute(
                "SELECT qualification_status FROM suppliers WHERE id=? AND org_id=?",
                (supplier_id, org_id),
            ).fetchone()
            if not supplier or supplier[0] != "approved":
                raise BusinessError("purchase orders require an approved supplier")
            self.conn.execute(
                """INSERT INTO purchase_orders
                   (id,org_id,supplier_id,currency,created_by,created_at,expected_delivery_date)
                   VALUES(?,?,?,?,?,?,?)""",
                (order_id, org_id, supplier_id, currency, claims["sub"], time.time(),
                 expected_delivery_date),
            )
            for line_id, product_id, quantity, price in normalized:
                self.conn.execute(
                    """INSERT INTO purchase_order_lines
                       (id,org_id,purchase_order_id,product_id,ordered_quantity,unit_price_minor)
                       VALUES(?,?,?,?,?,?)""",
                    (line_id, org_id, order_id, product_id, quantity, price),
                )
            self.ledger.append(claims["sub"], "procurement.po.create", order_id,
                               {"org": org_id, "supplier": supplier_id, "line_count": len(normalized),
                                "currency": currency,
                                "expected_delivery_date": expected_delivery_date})

    def approve_purchase_order(self, claims: dict, org_id: str, order_id: str) -> None:
        org_id = self._tenant(claims, org_id, "procurement:approve")
        order_id = _identifier(order_id, "purchase order id")
        with self._transaction():
            row = self.conn.execute(
                "SELECT status,created_by,supplier_id FROM purchase_orders WHERE id=? AND org_id=?",
                (order_id, org_id),
            ).fetchone()
            if not row:
                raise BusinessError("unknown purchase order")
            if row[0] != "draft":
                raise BusinessError("only draft purchase orders can be approved")
            if row[1] == claims["sub"]:
                raise BusinessError("purchase order creator cannot approve their own order")
            supplier = self.conn.execute(
                "SELECT qualification_status FROM suppliers WHERE id=? AND org_id=?",
                (row[2], org_id),
            ).fetchone()
            if not supplier or supplier[0] != "approved":
                raise BusinessError("supplier is not currently approved")
            self.conn.execute(
                """UPDATE purchase_orders SET status='approved',approved_by=?,approved_at=?
                   WHERE id=? AND org_id=?""",
                (claims["sub"], time.time(), order_id, org_id),
            )
            self.ledger.append(claims["sub"], "procurement.po.approve", order_id,
                               {"org": org_id, "supplier": row[2]})

    def receive_purchase_order_line(self, claims: dict, org_id: str, order_id: str,
                                    line_id: str, warehouse_id: str, batch_id: str,
                                    lot: str, expiry: str, quantity: int,
                                    idempotency_key: str) -> str:
        org_id = self._tenant(claims, org_id, "procurement:receive")
        order_id, line_id = _identifier(order_id, "purchase order id"), _identifier(line_id, "purchase order line id")
        warehouse_id, batch_id = _identifier(warehouse_id, "warehouse id"), _identifier(batch_id, "batch id")
        lot, idempotency_key = _identifier(lot, "lot"), _identifier(idempotency_key, "idempotency key")
        quantity, expiry = _positive_quantity(quantity), _expiry(expiry)
        with self._transaction():
            prior = self.conn.execute(
                "SELECT id FROM goods_receipts WHERE org_id=? AND idempotency_key=?",
                (org_id, idempotency_key),
            ).fetchone()
            if prior:
                return prior[0]
            order = self.conn.execute(
                "SELECT status,supplier_id,currency FROM purchase_orders WHERE id=? AND org_id=?",
                (order_id, org_id),
            ).fetchone()
            if not order or order[0] not in {"approved", "partially_received"}:
                raise BusinessError("purchase order is not open for receiving")
            line = self.conn.execute(
                """SELECT product_id,ordered_quantity,received_quantity,unit_price_minor
                   FROM purchase_order_lines WHERE id=? AND purchase_order_id=? AND org_id=?""",
                (line_id, order_id, org_id),
            ).fetchone()
            if not line:
                raise BusinessError("purchase order line not found")
            if quantity > line[1] - line[2]:
                raise BusinessError("received quantity exceeds outstanding order quantity")
            warehouse = self.conn.execute(
                "SELECT active FROM warehouses WHERE id=? AND org_id=?",
                (warehouse_id, org_id),
            ).fetchone()
            if not warehouse or not warehouse[0]:
                raise BusinessError("active receiving warehouse required")
            batch = self.conn.execute(
                "SELECT product_id,lot,expiry FROM batches WHERE id=? AND org_id=?",
                (batch_id, org_id),
            ).fetchone()
            if batch:
                if batch != (line[0], lot, expiry):
                    raise BusinessError("existing batch does not match product, lot and expiry")
            else:
                self.conn.execute(
                    """INSERT INTO batches(id,org_id,product_id,lot,expiry,status,created_at)
                       VALUES(?,?,?,?,?,'quarantine',?)""",
                    (batch_id, org_id, line[0], lot, expiry, time.time()),
                )
                self.ledger.append(claims["sub"], "batch.create", batch_id,
                                   {"org": org_id, "product": line[0], "lot": lot,
                                    "expiry": expiry, "status": "quarantine", "source": "purchase_order"})
            receipt_id = secrets.token_hex(16)
            now = time.time()
            self.conn.execute(
                """INSERT INTO goods_receipts
                   (id,org_id,purchase_order_id,line_id,batch_id,warehouse_id,quantity,
                    idempotency_key,received_by,received_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (receipt_id, org_id, order_id, line_id, batch_id, warehouse_id,
                 quantity, idempotency_key, claims["sub"], now),
            )
            self.conn.execute(
                """INSERT INTO inventory_cost_layers
                   (id,org_id,goods_receipt_id,warehouse_id,batch_id,quantity,
                    remaining_quantity,unit_cost_minor,currency,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (secrets.token_hex(16), org_id, receipt_id, warehouse_id, batch_id,
                 quantity, quantity, line[3], order[2], now),
            )
            received = line[2] + quantity
            self.conn.execute(
                """UPDATE purchase_order_lines SET received_quantity=?
                   WHERE id=? AND org_id=?""",
                (received, line_id, org_id),
            )
            remaining = self.conn.execute(
                """SELECT SUM(ordered_quantity-received_quantity)
                   FROM purchase_order_lines WHERE purchase_order_id=? AND org_id=?""",
                (order_id, org_id),
            ).fetchone()[0]
            self.conn.execute(
                "UPDATE purchase_orders SET status=? WHERE id=? AND org_id=?",
                ("received" if remaining == 0 else "partially_received", order_id, org_id),
            )
            self.ledger.append(claims["sub"], "procurement.goods_receipt", receipt_id,
                               {"org": org_id, "purchase_order": order_id, "line": line_id,
                                "batch": batch_id, "warehouse": warehouse_id,
                                "quantity": quantity, "idempotency_key": idempotency_key})
            return receipt_id

    def purchase_order(self, claims: dict, org_id: str, order_id: str) -> dict:
        org_id = self._tenant(claims, org_id, "procurement:read")
        order_id = _identifier(order_id, "purchase order id")
        order = self.conn.execute(
            """SELECT id,supplier_id,status,currency,created_by,approved_by,created_at,approved_at,expected_delivery_date
               FROM purchase_orders WHERE id=? AND org_id=?""",
            (order_id, org_id),
        ).fetchone()
        if not order:
            raise BusinessError("unknown purchase order")
        lines = self.conn.execute(
            """SELECT id,product_id,ordered_quantity,received_quantity,unit_price_minor
               FROM purchase_order_lines WHERE purchase_order_id=? AND org_id=? ORDER BY id""",
            (order_id, org_id),
        ).fetchall()
        return {"id": order[0], "supplier_id": order[1], "status": order[2], "currency": order[3],
                "created_by": order[4], "approved_by": order[5], "created_at": order[6],
                "approved_at": order[7], "expected_delivery_date": order[8],
                "lines": [{"id": r[0], "product_id": r[1], "ordered_quantity": r[2],
                           "received_quantity": r[3], "unit_price_minor": r[4]} for r in lines]}

    def create_site(self, claims: dict, org_id: str, site_id: str, code: str, name: str,
                    site_type: str = "facility") -> None:
        org_id = self._tenant(claims, org_id, "warehouse:manage")
        site_id, code = _identifier(site_id, "site id"), _identifier(code, "site code")
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 160:
            raise BusinessError("site name is required (max 160 characters)")
        if site_type not in {"facility", "warehouse", "pharmacy", "hospital", "factory", "office", "other"}:
            raise BusinessError("unsupported site type")
        with self._transaction():
            self.conn.execute(
                "INSERT INTO sites(id,org_id,code,name,site_type) VALUES(?,?,?,?,?)",
                (site_id, org_id, code, name.strip(), site_type),
            )
            self.ledger.append(claims["sub"], "site.create", site_id, {"org": org_id, "code": code})

    def create_warehouse(self, claims: dict, org_id: str, warehouse_id: str, site_id: str,
                         code: str, name: str) -> None:
        org_id = self._tenant(claims, org_id, "warehouse:manage")
        warehouse_id, site_id = _identifier(warehouse_id, "warehouse id"), _identifier(site_id, "site id")
        code = _identifier(code, "warehouse code")
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 160:
            raise BusinessError("warehouse name is required (max 160 characters)")
        with self._transaction():
            self.conn.execute(
                "INSERT INTO warehouses(id,org_id,site_id,code,name) VALUES(?,?,?,?,?)",
                (warehouse_id, org_id, site_id, code, name.strip()),
            )
            self.ledger.append(claims["sub"], "warehouse.create", warehouse_id,
                               {"org": org_id, "site": site_id, "code": code})

    def register_product(self, claims: dict, org_id: str, product_id: str, gtin: str,
                         name: str, strength: str | None = None, dosage_form: str | None = None,
                         manufacturer_name: str | None = None) -> None:
        org_id = self._tenant(claims, org_id, "catalog:manage")
        product_id = _identifier(product_id, "product id")
        if not isinstance(gtin, str) or not is_valid_gtin(gtin):
            raise BusinessError("GTIN must contain 8, 12, 13 or 14 digits")
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 200:
            raise BusinessError("product name is required (max 200 characters)")
        for label, value in (("strength", strength), ("dosage form", dosage_form),
                             ("manufacturer name", manufacturer_name)):
            if value is not None and (not isinstance(value, str) or len(value) > 120):
                raise BusinessError(f"{label} must be at most 120 characters")
        with self._transaction():
            self.conn.execute(
                """INSERT INTO business_products
                   (id,org_id,gtin,name,strength,dosage_form,manufacturer_name,created_at)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (product_id, org_id, gtin, name.strip(), strength, dosage_form, manufacturer_name, time.time()),
            )
            self.ledger.append(claims["sub"], "catalog.product.create", product_id,
                               {"org": org_id, "gtin": gtin})

    def create_batch(self, claims: dict, org_id: str, batch_id: str, product_id: str,
                     lot: str, expiry: str, status: str = "quarantine") -> None:
        org_id = self._tenant(claims, org_id, "batch:manage")
        batch_id, product_id, lot = (_identifier(batch_id, "batch id"),
                                     _identifier(product_id, "product id"),
                                     _identifier(lot, "lot"))
        expiry = _expiry(expiry)
        if status not in {"quarantine", "released"}:
            raise BusinessError("new batches may only start in quarantine or released status")
        if status == "released":
            require(claims, "batch:release")
        with self._transaction():
            self.conn.execute(
                "INSERT INTO batches(id,org_id,product_id,lot,expiry,status,created_at) VALUES(?,?,?,?,?,?,?)",
                (batch_id, org_id, product_id, lot, expiry, status, time.time()),
            )
            self.ledger.append(claims["sub"], "batch.create", batch_id,
                               {"org": org_id, "product": product_id, "lot": lot, "expiry": expiry, "status": status})

    def set_batch_status(self, claims: dict, org_id: str, batch_id: str, status: str) -> None:
        org_id = self._tenant(claims, org_id, "batch:manage")
        batch_id = _identifier(batch_id, "batch id")
        if status not in {"quarantine", "released", "recalled", "blocked", "expired"}:
            raise BusinessError("invalid batch status")
        if status == "released":
            require(claims, "batch:release")
        with self._transaction():
            row = self.conn.execute("SELECT status FROM batches WHERE id=? AND org_id=?",
                                    (batch_id, org_id)).fetchone()
            if not row:
                raise BusinessError("unknown batch")
            current = row[0]
            allowed = {
                "quarantine": {"released", "blocked"},
                "released": {"quarantine", "recalled", "blocked", "expired"},
                "recalled": {"blocked"},
                "blocked": set(),
                "expired": set(),
            }
            if status not in allowed[current]:
                raise BusinessError(f"invalid batch status transition: {current} -> {status}")
            self.conn.execute("UPDATE batches SET status=? WHERE id=? AND org_id=?",
                              (status, batch_id, org_id))
            self.ledger.append(claims["sub"], "batch.status", batch_id,
                               {"org": org_id, "from": current, "to": status})

    def _post_movement(self, claims: dict, org_id: str, warehouse_id: str, batch_id: str,
                       movement_type: str, quantity: int, reference: str, idempotency_key: str) -> int:
        quantity = _positive_quantity(quantity)
        warehouse_id, batch_id = _identifier(warehouse_id, "warehouse id"), _identifier(batch_id, "batch id")
        idempotency_key = _identifier(idempotency_key, "idempotency key")
        if not isinstance(reference, str) or not reference.strip() or len(reference) > 160:
            raise BusinessError("reference is required (max 160 characters)")
        existing = self.conn.execute(
            "SELECT id FROM inventory_movements WHERE org_id=? AND idempotency_key=?",
            (org_id, idempotency_key),
        ).fetchone()
        if existing:
            return existing[0]
        batch = self.conn.execute("SELECT expiry,status FROM batches WHERE id=? AND org_id=?",
                                  (batch_id, org_id)).fetchone()
        if not batch:
            raise BusinessError("unknown batch")
        if movement_type in {"receipt", "adjustment_in"} and batch[1] != "released":
            raise BusinessError("stock can only be received into a released batch")
        if movement_type == "dispatch":
            if batch[1] != "released":
                raise BusinessError("only released batches can be dispatched")
            if batch[0] < date.today().isoformat():
                raise BusinessError("expired stock cannot be dispatched")
        balance = self.conn.execute(
            "SELECT on_hand,reserved FROM inventory_balances WHERE org_id=? AND warehouse_id=? AND batch_id=?",
            (org_id, warehouse_id, batch_id),
        ).fetchone()
        on_hand, reserved = balance if balance else (0, 0)
        delta = quantity if movement_type in {"receipt", "adjustment_in"} else -quantity
        if on_hand + delta < reserved:
            raise BusinessError("insufficient available stock")
        if on_hand + delta < 0:
            raise BusinessError("insufficient on-hand stock")
        now = time.time()
        self.conn.execute(
            """INSERT INTO inventory_movements
               (org_id,warehouse_id,batch_id,movement_type,quantity,reference,actor_id,idempotency_key,occurred_at)
               VALUES(?,?,?,?,?,?,?,?,?)""",
            (org_id, warehouse_id, batch_id, movement_type, quantity, reference.strip(),
             claims["sub"], idempotency_key, now),
        )
        self.conn.execute(
            """INSERT INTO inventory_balances(org_id,warehouse_id,batch_id,on_hand,reserved,updated_at)
               VALUES(?,?,?,?,?,?)
               ON CONFLICT(org_id,warehouse_id,batch_id) DO UPDATE SET
                 on_hand=excluded.on_hand, updated_at=excluded.updated_at""",
            (org_id, warehouse_id, batch_id, on_hand + delta, reserved, now),
        )
        cur = self.conn.execute("SELECT last_insert_rowid()").fetchone()
        movement_id = cur[0]
        self.ledger.append(claims["sub"], f"inventory.{movement_type}", str(movement_id),
                           {"org": org_id, "warehouse": warehouse_id, "batch": batch_id,
                            "quantity": quantity, "reference": reference.strip(), "idempotency_key": idempotency_key})
        return movement_id

    def receive_stock(self, claims: dict, org_id: str, warehouse_id: str, batch_id: str,
                      quantity: int, reference: str, idempotency_key: str) -> int:
        org_id = self._tenant(claims, org_id, "inventory:receive")
        with self._transaction():
            return self._post_movement(claims, org_id, warehouse_id, batch_id,
                                       "receipt", quantity, reference, idempotency_key)

    def dispatch_stock(self, claims: dict, org_id: str, warehouse_id: str, batch_id: str,
                       quantity: int, reference: str, idempotency_key: str) -> int:
        org_id = self._tenant(claims, org_id, "inventory:dispatch")
        with self._transaction():
            return self._post_movement(claims, org_id, warehouse_id, batch_id,
                                       "dispatch", quantity, reference, idempotency_key)

    def adjust_stock(self, claims: dict, org_id: str, warehouse_id: str, batch_id: str,
                     quantity: int, direction: str, reference: str, idempotency_key: str) -> int:
        org_id = self._tenant(claims, org_id, "inventory:adjust")
        if direction not in {"in", "out"}:
            raise BusinessError("direction must be 'in' or 'out'")
        with self._transaction():
            return self._post_movement(claims, org_id, warehouse_id, batch_id,
                                       f"adjustment_{direction}", quantity, reference, idempotency_key)

    def dispatch_fefo(self, claims: dict, org_id: str, warehouse_id: str, product_id: str,
                      quantity: int, reference: str, idempotency_key: str) -> list[dict]:
        """Dispatch across released batches in FEFO order as one atomic operation."""
        org_id = self._tenant(claims, org_id, "inventory:dispatch")
        quantity = _positive_quantity(quantity)
        warehouse_id = _identifier(warehouse_id, "warehouse id")
        product_id = _identifier(product_id, "product id")
        key = _identifier(idempotency_key, "idempotency key")
        with self._transaction():
            already = self.conn.execute(
                "SELECT id FROM inventory_movements WHERE org_id=? AND substr(idempotency_key,1,?)=?",
                (org_id, len(key) + 1, key + "."),
            ).fetchall()
            if already:
                rows = self.conn.execute(
                    """SELECT id,batch_id,quantity FROM inventory_movements
                       WHERE org_id=? AND substr(idempotency_key,1,?)=? ORDER BY id""",
                    (org_id, len(key) + 1, key + "."),
                ).fetchall()
                return [{"movement_id": r[0], "batch_id": r[1], "quantity": r[2]} for r in rows]
            rows = self.conn.execute(
                """SELECT b.id,b.expiry,ib.on_hand,ib.reserved
                   FROM batches b JOIN inventory_balances ib ON ib.batch_id=b.id AND ib.org_id=b.org_id
                   WHERE b.org_id=? AND b.product_id=? AND ib.warehouse_id=?
                     AND b.status='released' AND b.expiry>=?
                   ORDER BY b.expiry ASC,b.id ASC""",
                (org_id, product_id, warehouse_id, date.today().isoformat()),
            ).fetchall()
            remaining = quantity
            plan = []
            for batch_id, expiry, on_hand, reserved in rows:
                available = on_hand - reserved
                take = min(available, remaining)
                if take > 0:
                    plan.append((batch_id, take))
                    remaining -= take
                if remaining == 0:
                    break
            if remaining:
                raise BusinessError("insufficient non-expired released stock for FEFO dispatch")
            result = []
            for index, (batch_id, take) in enumerate(plan, start=1):
                movement_id = self._post_movement(
                    claims, org_id, warehouse_id, batch_id, "dispatch", take,
                    reference, f"{key}.{index}",
                )
                result.append({"movement_id": movement_id, "batch_id": batch_id, "quantity": take})
            return result

    def inventory(self, claims: dict, org_id: str, warehouse_id: str | None = None) -> list[dict]:
        org_id = self._tenant(claims, org_id, "inventory:read")
        if warehouse_id is not None:
            warehouse_id = _identifier(warehouse_id, "warehouse id")
            rows = self.conn.execute(
                """SELECT ib.warehouse_id,ib.batch_id,p.id,p.gtin,p.name,b.lot,b.expiry,b.status,
                          ib.on_hand,ib.reserved,(ib.on_hand-ib.reserved) AS available
                   FROM inventory_balances ib
                   JOIN batches b ON b.id=ib.batch_id AND b.org_id=ib.org_id
                   JOIN business_products p ON p.id=b.product_id AND p.org_id=b.org_id
                   WHERE ib.org_id=? AND ib.warehouse_id=? ORDER BY b.expiry,b.id""",
                (org_id, warehouse_id),
            ).fetchall()
        else:
            rows = self.conn.execute(
                """SELECT ib.warehouse_id,ib.batch_id,p.id,p.gtin,p.name,b.lot,b.expiry,b.status,
                          ib.on_hand,ib.reserved,(ib.on_hand-ib.reserved) AS available
                   FROM inventory_balances ib
                   JOIN batches b ON b.id=ib.batch_id AND b.org_id=ib.org_id
                   JOIN business_products p ON p.id=b.product_id AND p.org_id=b.org_id
                   WHERE ib.org_id=? ORDER BY b.expiry,b.id""", (org_id,),
            ).fetchall()
        keys = ("warehouse_id","batch_id","product_id","gtin","product_name","lot","expiry",
                "batch_status","on_hand","reserved","available")
        return [dict(zip(keys, row)) for row in rows]

    def expiry_report(self, claims: dict, org_id: str, within_days: int = 90) -> list[dict]:
        org_id = self._tenant(claims, org_id, "inventory:read")
        if isinstance(within_days, bool) or not isinstance(within_days, int) or not 1 <= within_days <= 730:
            raise BusinessError("within_days must be between 1 and 730")
        today = date.today()
        cutoff = date.fromordinal(today.toordinal() + within_days).isoformat()
        rows = self.conn.execute(
            """SELECT ib.warehouse_id,ib.batch_id,p.name,b.lot,b.expiry,ib.on_hand,ib.reserved
               FROM inventory_balances ib
               JOIN batches b ON b.id=ib.batch_id AND b.org_id=ib.org_id
               JOIN business_products p ON p.id=b.product_id AND p.org_id=b.org_id
               WHERE ib.org_id=? AND ib.on_hand>0 AND b.expiry<=?
               ORDER BY b.expiry,b.id""", (org_id, cutoff),
        ).fetchall()
        return [{"warehouse_id":r[0],"batch_id":r[1],"product_name":r[2],"lot":r[3],
                 "expiry":r[4],"on_hand":r[5],"reserved":r[6],
                 "expired":r[4] < today.isoformat()} for r in rows]


    def supplier_intelligence(self, claims: dict, org_id: str) -> dict:
        """Evidence-based supplier scorecards; never infer delivery lead times or quality failures."""
        org_id = self._tenant(claims, org_id, "procurement:read")
        rows = self.conn.execute(
            """SELECT s.id,s.legal_name,s.license_ref,s.qualification_status,
                      COUNT(DISTINCT po.id),
                      COALESCE(SUM(CASE WHEN po.status NOT IN ('draft','cancelled')
                                        THEN pol.ordered_quantity ELSE 0 END),0),
                      COALESCE(SUM(CASE WHEN po.status NOT IN ('draft','cancelled')
                                        THEN pol.received_quantity ELSE 0 END),0),
                      COUNT(DISTINCT CASE WHEN po.status='draft' THEN po.id END),
                      COUNT(DISTINCT CASE WHEN po.status='approved' THEN po.id END),
                      COUNT(DISTINCT CASE WHEN po.status='partially_received' THEN po.id END),
                      COUNT(DISTINCT CASE WHEN po.status='received' THEN po.id END),
                      COUNT(DISTINCT CASE WHEN po.status='cancelled' THEN po.id END)
               FROM suppliers s
               LEFT JOIN purchase_orders po
                 ON po.supplier_id=s.id AND po.org_id=s.org_id
               LEFT JOIN purchase_order_lines pol
                 ON pol.purchase_order_id=po.id AND pol.org_id=po.org_id
               WHERE s.org_id=?
               GROUP BY s.id,s.legal_name,s.license_ref,s.qualification_status
               ORDER BY s.legal_name COLLATE NOCASE,s.id""",
            (org_id,),
        ).fetchall()

        receipt_rows = self.conn.execute(
            """SELECT po.supplier_id,b.status,COUNT(DISTINCT gr.id),COALESCE(SUM(gr.quantity),0)
               FROM goods_receipts gr
               JOIN purchase_orders po
                 ON po.id=gr.purchase_order_id AND po.org_id=gr.org_id
               JOIN batches b ON b.id=gr.batch_id AND b.org_id=gr.org_id
               WHERE gr.org_id=?
               GROUP BY po.supplier_id,b.status""",
            (org_id,),
        ).fetchall()
        receipt_status = {}
        for supplier_id, batch_status, receipt_count, quantity in receipt_rows:
            item = receipt_status.setdefault(supplier_id, {})
            item[batch_status] = {
                "receipt_count": receipt_count,
                "received_quantity": quantity,
            }

        price_rows = self.conn.execute(
            """SELECT po.supplier_id,pol.product_id,p.name,po.currency,
                      pol.ordered_quantity,pol.unit_price_minor
               FROM purchase_order_lines pol
               JOIN purchase_orders po
                 ON po.id=pol.purchase_order_id AND po.org_id=pol.org_id
               JOIN business_products p
                 ON p.id=pol.product_id AND p.org_id=pol.org_id
               WHERE po.org_id=? AND po.status IN ('approved','partially_received','received')
               ORDER BY pol.product_id,po.currency,po.supplier_id""",
            (org_id,),
        ).fetchall()
        product_groups = {}
        for supplier_id, product_id, product_name, currency, quantity, unit_price in price_rows:
            key = (product_id, currency)
            group = product_groups.setdefault(key, {"product_name": product_name, "suppliers": {}})
            supplier = group["suppliers"].setdefault(supplier_id, {"units": 0, "value": 0})
            supplier["units"] += quantity
            supplier["value"] += quantity * unit_price

        comparisons = {}
        for (product_id, currency), group in product_groups.items():
            suppliers = group["suppliers"]
            for supplier_id, own in suppliers.items():
                peers = [item for peer_id, item in suppliers.items() if peer_id != supplier_id]
                if not peers or own["units"] <= 0:
                    continue
                peer_units = sum(item["units"] for item in peers)
                own_average = own["value"] / own["units"]
                peer_average = sum(item["value"] for item in peers) / peer_units
                delta = ((own_average - peer_average) * 100 / peer_average) if peer_average else None
                comparisons.setdefault(supplier_id, []).append({
                    "product_id": product_id,
                    "product_name": group["product_name"],
                    "currency": currency,
                    "supplier_weighted_unit_price_minor": round(own_average, 2),
                    "peer_weighted_unit_price_minor": round(peer_average, 2),
                    "delta_vs_peers_percent": round(delta, 2) if delta is not None else None,
                    "peer_supplier_count": len(peers),
                    "basis": "quantity-weighted purchase-order unit prices; same product and currency",
                })

        delivery_rows = self.conn.execute(
            """SELECT po.id,po.supplier_id,po.expected_delivery_date,po.status,
                      COALESCE(SUM(pol.ordered_quantity),0),
                      COALESCE(SUM((SELECT SUM(gr.quantity)
                                    FROM goods_receipts gr
                                    WHERE gr.line_id=pol.id AND gr.org_id=pol.org_id
                                      AND date(gr.received_at,'unixepoch')<=po.expected_delivery_date)),0),
                      COALESCE(SUM(pol.ordered_quantity-pol.received_quantity),0)
               FROM purchase_orders po
               LEFT JOIN purchase_order_lines pol
                 ON pol.purchase_order_id=po.id AND pol.org_id=po.org_id
               WHERE po.org_id=? AND po.status NOT IN ('draft','cancelled')
                 AND po.expected_delivery_date IS NOT NULL
               GROUP BY po.id,po.supplier_id,po.expected_delivery_date,po.status""",
            (org_id,),
        ).fetchall()
        as_of_date = datetime.now(UTC).date().isoformat()
        delivery_metrics = {}
        for (_order_id, supplier_id, due_date, order_status, ordered_units,
             on_time_units, outstanding_units) in delivery_rows:
            if due_date >= as_of_date:
                continue
            metric = delivery_metrics.setdefault(supplier_id, {
                "due_order_count": 0, "due_order_units": 0,
                "on_time_received_units": 0, "overdue_open_order_count": 0,
                "overdue_open_units": 0, "as_of_date": as_of_date,
            })
            metric["due_order_count"] += 1
            metric["due_order_units"] += ordered_units
            metric["on_time_received_units"] += on_time_units
            if outstanding_units > 0 and order_status != "received":
                metric["overdue_open_order_count"] += 1
                metric["overdue_open_units"] += outstanding_units
        for metric in delivery_metrics.values():
            metric["on_time_delivery_percent"] = (
                round(metric["on_time_received_units"] * 100 / metric["due_order_units"], 1)
                if metric["due_order_units"] else None
            )

        suppliers_out = []
        totals = {
            "supplier_count": len(rows),
            "approved_suppliers": 0,
            "pending_suppliers": 0,
            "suspended_or_rejected_suppliers": 0,
            "ordered_units": 0,
            "received_units": 0,
        }
        for row in rows:
            (supplier_id, legal_name, license_ref, qualification, po_count,
             ordered, received, draft_count, approved_count, partial_count,
             received_count, cancelled_count) = row
            if qualification == "approved":
                totals["approved_suppliers"] += 1
            elif qualification == "pending":
                totals["pending_suppliers"] += 1
            else:
                totals["suspended_or_rejected_suppliers"] += 1
            totals["ordered_units"] += ordered
            totals["received_units"] += received
            completion = round(received * 100 / ordered, 1) if ordered else None
            suppliers_out.append({
                "supplier_id": supplier_id,
                "legal_name": legal_name,
                "license_ref": license_ref,
                "qualification_status": qualification,
                "purchase_order_count": po_count,
                "purchase_order_status_counts": {
                    "draft": draft_count or 0,
                    "approved": approved_count or 0,
                    "partially_received": partial_count or 0,
                    "received": received_count or 0,
                    "cancelled": cancelled_count or 0,
                },
                "ordered_units": ordered,
                "received_units": received,
                "outstanding_units": max(ordered - received, 0),
                "unit_receipt_completion_percent": completion,
                "receipt_batch_status_snapshot": receipt_status.get(supplier_id, {}),
                "same_product_currency_price_comparisons": comparisons.get(supplier_id, []),
                "delivery_performance": delivery_metrics.get(supplier_id, {
                    "due_order_count": 0, "due_order_units": 0,
                    "on_time_received_units": 0, "on_time_delivery_percent": None,
                    "overdue_open_order_count": 0, "overdue_open_units": 0,
                    "as_of_date": as_of_date,
                }),
                "evidence_coverage": {
                    "purchase_order_history": po_count > 0,
                    "goods_receipt_history": bool(receipt_status.get(supplier_id)),
                    "peer_price_benchmark": bool(comparisons.get(supplier_id)),
                    "delivery_timeliness": bool(delivery_metrics.get(supplier_id)),
                    "supplier_quality_rejection_rate": "not_available_no_receipt_level_disposition_history",
                },
            })
        return {
            "totals": totals,
            "suppliers": suppliers_out,
            "methodology": {
                "completion": "received units divided by ordered units for non-draft, non-cancelled purchase orders",
                "price_comparison": "quantity-weighted purchase-order unit prices, compared only for the same product and currency",
                "batch_status": "current batch status snapshot for batches linked to supplier receipts; not a receipt-level supplier quality verdict",
                "not_scored": [
                    "delivery timeliness is scored only for orders with an expected delivery date earlier than the UTC as-of date; legacy and undated orders are excluded",
                    "supplier rejection rate is not scored because receipt-level quality disposition history is not captured",
                    "no opaque composite supplier risk score is generated",
                ],
            },
            "scope": "organization",
        }

    def supplier_concentration_risk(self, claims: dict, org_id: str, window_days: int = 365) -> dict:
        """Show product sourcing concentration from recent, qualified supplier orders."""
        org_id = self._tenant(claims, org_id, "procurement:read")
        if isinstance(window_days, bool) or not isinstance(window_days, int) or not 30 <= window_days <= 730:
            raise BusinessError("window_days must be between 30 and 730")
        cutoff = time.time() - window_days * 86400
        rows = self.conn.execute(
            """SELECT pol.product_id,p.name,po.supplier_id,s.legal_name,
                      SUM(pol.ordered_quantity),SUM(pol.received_quantity)
               FROM purchase_order_lines pol
               JOIN purchase_orders po
                 ON po.id=pol.purchase_order_id AND po.org_id=pol.org_id
               JOIN suppliers s ON s.id=po.supplier_id AND s.org_id=po.org_id
               JOIN business_products p ON p.id=pol.product_id AND p.org_id=pol.org_id
               WHERE po.org_id=? AND po.created_at>=?
                 AND po.status IN ('approved','partially_received','received')
                 AND s.qualification_status='approved'
               GROUP BY pol.product_id,p.name,po.supplier_id,s.legal_name
               ORDER BY p.name COLLATE NOCASE,s.legal_name COLLATE NOCASE""",
            (org_id, cutoff),
        ).fetchall()
        products = {}
        for product_id, product_name, supplier_id, supplier_name, ordered, received in rows:
            item = products.setdefault(product_id, {
                "product_id": product_id, "product_name": product_name, "suppliers": []
            })
            item["suppliers"].append({
                "supplier_id": supplier_id, "supplier_name": supplier_name,
                "ordered_units": ordered or 0, "received_units": received or 0,
            })
        output = []
        for item in products.values():
            ranked = sorted(item["suppliers"], key=lambda s: (-s["ordered_units"], s["supplier_name"].casefold()))
            total_units = sum(s["ordered_units"] for s in ranked)
            top = ranked[0] if ranked else None
            share = round(top["ordered_units"] * 100 / total_units, 1) if top and total_units else None
            count = len(ranked)
            if count <= 1:
                risk = "single_source"
            elif share is not None and share >= 80:
                risk = "high_concentration"
            elif share is not None and share >= 60:
                risk = "moderate_concentration"
            else:
                risk = "diversified"
            item.update({
                "qualified_supplier_count_with_recent_order_history": count,
                "ordered_units_in_window": total_units,
                "leading_supplier_id": top["supplier_id"] if top else None,
                "leading_supplier_name": top["supplier_name"] if top else None,
                "leading_supplier_share_percent": share,
                "risk_level": risk,
                "alternative_suppliers_with_recent_order_history": [
                    {"supplier_id": s["supplier_id"], "supplier_name": s["supplier_name"]}
                    for s in ranked[1:]
                ],
                "suppliers": ranked,
                "evidence_window_days": window_days,
            })
            output.append(item)
        output.sort(key=lambda p: (
            0 if p["risk_level"] == "single_source" else
            1 if p["risk_level"] == "high_concentration" else
            2 if p["risk_level"] == "moderate_concentration" else 3,
            -(p["leading_supplier_share_percent"] or 0), p["product_name"].casefold()
        ))
        return {
            "as_of_epoch": int(time.time()),
            "window_days": window_days,
            "products_analyzed": len(output),
            "single_source_products": sum(p["risk_level"] == "single_source" for p in output),
            "high_concentration_products": sum(p["risk_level"] == "high_concentration" for p in output),
            "products": output,
            "methodology": "Concentration is based on ordered units from approved suppliers with non-draft, non-cancelled purchase orders created within the selected window. Alternative suppliers are shown only when qualification is approved and recent purchase-order history exists. This is a sourcing exposure indicator, not proof of capacity, availability, or product equivalence.",
            "scope": "organization",
        }


    def create_rfq(
        self, claims: dict, org_id: str, rfq_id: str, product_id: str,
        requested_quantity: int, currency: str, closing_date: str,
        supplier_ids: list[str],
    ) -> None:
        """Create a tenant-scoped RFQ and invite currently approved suppliers."""
        org_id = self._tenant(claims, org_id, "procurement:manage")
        rfq_id = _identifier(rfq_id, "RFQ id")
        product_id = _identifier(product_id, "product id")
        requested_quantity = _positive_quantity(requested_quantity)
        if currency not in {"EUR", "USD", "GBP", "IRR", "AED"}:
            raise BusinessError("unsupported RFQ currency")
        try:
            parsed_close = date.fromisoformat(closing_date)
        except (TypeError, ValueError):
            raise BusinessError("closing_date must be a valid ISO date (YYYY-MM-DD)")
        if parsed_close.isoformat() != closing_date or parsed_close < date.today():
            raise BusinessError("closing_date must be today or a future date in YYYY-MM-DD format")
        if not isinstance(supplier_ids, list) or not 1 <= len(supplier_ids) <= 100:
            raise BusinessError("RFQ must invite between 1 and 100 suppliers")
        normalized_ids = [_identifier(item, "supplier id") for item in supplier_ids]
        if len(set(normalized_ids)) != len(normalized_ids):
            raise BusinessError("duplicate supplier invitations are not allowed")
        with self._transaction():
            product = self.conn.execute(
                "SELECT id FROM business_products WHERE id=? AND org_id=? AND active=1",
                (product_id, org_id),
            ).fetchone()
            if not product:
                raise BusinessError("active product not found in this organization")
            placeholders = ",".join("?" for _ in normalized_ids)
            approved = {
                row[0] for row in self.conn.execute(
                    f"SELECT id FROM suppliers WHERE org_id=? AND qualification_status='approved' AND id IN ({placeholders})",
                    (org_id, *normalized_ids),
                ).fetchall()
            }
            if approved != set(normalized_ids):
                raise BusinessError("all invited suppliers must be currently approved in this organization")
            now = time.time()
            self.conn.execute(
                """INSERT INTO procurement_rfqs
                   (id,org_id,product_id,requested_quantity,currency,closing_date,created_by,created_at)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (rfq_id, org_id, product_id, requested_quantity, currency,
                 closing_date, claims["sub"], now),
            )
            self.conn.executemany(
                """INSERT INTO procurement_rfq_invitations(rfq_id,org_id,supplier_id,invited_at)
                   VALUES(?,?,?,?)""",
                [(rfq_id, org_id, supplier_id, now) for supplier_id in normalized_ids],
            )
            self.ledger.append(
                claims["sub"], "procurement.rfq.create", rfq_id,
                {"org": org_id, "product": product_id, "quantity": requested_quantity,
                 "currency": currency, "closing_date": closing_date,
                 "invited_supplier_count": len(normalized_ids), "invited_suppliers": normalized_ids},
            )

    def submit_rfq_quote(
        self, claims: dict, org_id: str, rfq_id: str, supplier_id: str,
        unit_price_minor: int, currency: str, minimum_order_quantity: int,
        lead_time_days: int, valid_until: str, notes: str = "",
    ) -> str:
        """Record a supplier quote entered by an authorized organization user."""
        org_id = self._tenant(claims, org_id, "procurement:manage")
        rfq_id = _identifier(rfq_id, "RFQ id")
        supplier_id = _identifier(supplier_id, "supplier id")
        if isinstance(unit_price_minor, bool) or not isinstance(unit_price_minor, int) or not 0 <= unit_price_minor <= 10**12:
            raise BusinessError("unit_price_minor must be a non-negative integer")
        minimum_order_quantity = _positive_quantity(minimum_order_quantity)
        if isinstance(lead_time_days, bool) or not isinstance(lead_time_days, int) or not 1 <= lead_time_days <= 730:
            raise BusinessError("lead_time_days must be between 1 and 730")
        if not isinstance(notes, str) or len(notes) > 1000:
            raise BusinessError("quote notes must be at most 1000 characters")
        try:
            parsed_validity = date.fromisoformat(valid_until)
        except (TypeError, ValueError):
            raise BusinessError("valid_until must be a valid ISO date (YYYY-MM-DD)")
        if parsed_validity.isoformat() != valid_until or parsed_validity < date.today():
            raise BusinessError("quote validity must be today or a future date")
        quote_id = secrets.token_hex(16)
        with self._transaction():
            rfq = self.conn.execute(
                "SELECT currency,status,closing_date FROM procurement_rfqs WHERE id=? AND org_id=?",
                (rfq_id, org_id),
            ).fetchone()
            if not rfq:
                raise BusinessError("unknown RFQ")
            if rfq[1] != "open" or rfq[2] < date.today().isoformat():
                raise BusinessError("RFQ is not open for quotes")
            if currency != rfq[0]:
                raise BusinessError("quote currency must match the RFQ currency")
            supplier = self.conn.execute(
                """SELECT s.qualification_status FROM suppliers s
                   JOIN procurement_rfq_invitations i
                     ON i.supplier_id=s.id AND i.org_id=s.org_id
                   WHERE i.rfq_id=? AND s.id=? AND s.org_id=?""",
                (rfq_id, supplier_id, org_id),
            ).fetchone()
            if not supplier or supplier[0] != "approved":
                raise BusinessError("quote requires an invited, currently approved supplier")
            try:
                self.conn.execute(
                    """INSERT INTO procurement_rfq_quotes
                       (id,org_id,rfq_id,supplier_id,unit_price_minor,currency,
                        minimum_order_quantity,lead_time_days,valid_until,notes,submitted_by,submitted_at)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (quote_id, org_id, rfq_id, supplier_id, unit_price_minor, currency,
                     minimum_order_quantity, lead_time_days, valid_until, notes.strip(),
                     claims["sub"], time.time()),
                )
            except sqlite3.IntegrityError as exc:
                raise BusinessError("this supplier has already submitted a quote for the RFQ") from exc
            self.ledger.append(
                claims["sub"], "procurement.rfq.quote.submit", quote_id,
                {"org": org_id, "rfq": rfq_id, "supplier": supplier_id,
                 "currency": currency, "unit_price_minor": unit_price_minor,
                 "minimum_order_quantity": minimum_order_quantity,
                 "lead_time_days": lead_time_days, "valid_until": valid_until},
            )
        return quote_id

    def rfq_detail(self, claims: dict, org_id: str, rfq_id: str) -> dict:
        org_id = self._tenant(claims, org_id, "procurement:read")
        rfq_id = _identifier(rfq_id, "RFQ id")
        row = self.conn.execute(
            """SELECT r.id,r.product_id,p.name,r.requested_quantity,r.currency,
                      r.closing_date,r.status,r.created_by,r.created_at,
                      r.purchase_order_id
               FROM procurement_rfqs r
               JOIN business_products p ON p.id=r.product_id AND p.org_id=r.org_id
               WHERE r.id=? AND r.org_id=?""",
            (rfq_id, org_id),
        ).fetchone()
        if not row:
            raise BusinessError("unknown RFQ")
        invitations = self.conn.execute(
            """SELECT s.id,s.legal_name,s.qualification_status,i.invited_at
               FROM procurement_rfq_invitations i
               JOIN suppliers s ON s.id=i.supplier_id AND s.org_id=i.org_id
               WHERE i.rfq_id=? AND i.org_id=? ORDER BY s.legal_name COLLATE NOCASE""",
            (rfq_id, org_id),
        ).fetchall()
        quotes = self.conn.execute(
            """SELECT q.id,q.supplier_id,s.legal_name,q.unit_price_minor,q.currency,
                      q.minimum_order_quantity,q.lead_time_days,q.valid_until,q.notes,
                      q.submitted_at,q.status
               FROM procurement_rfq_quotes q
               JOIN suppliers s ON s.id=q.supplier_id AND s.org_id=q.org_id
               WHERE q.rfq_id=? AND q.org_id=?
               ORDER BY q.unit_price_minor,q.lead_time_days,s.legal_name COLLATE NOCASE""",
            (rfq_id, org_id),
        ).fetchall()
        quote_list = [{
            "quote_id": q[0], "supplier_id": q[1], "supplier_name": q[2],
            "unit_price_minor": q[3], "currency": q[4],
            "minimum_order_quantity": q[5], "lead_time_days": q[6],
            "valid_until": q[7], "notes": q[8], "submitted_at": q[9], "status": q[10],
            "meets_requested_quantity": q[5] <= row[3],
            "is_valid": q[7] >= date.today().isoformat(),
        } for q in quotes]
        comparable = [
            q for q in quote_list
            if q["currency"] == row[4] and q["meets_requested_quantity"] and q["is_valid"]
            and next((i[2] for i in invitations if i[0] == q["supplier_id"]), None) == "approved"
        ]
        return {
            "rfq_id": row[0], "product_id": row[1], "product_name": row[2],
            "requested_quantity": row[3], "currency": row[4], "closing_date": row[5],
            "status": row[6], "created_by": row[7], "created_at": row[8],
            "purchase_order_id": row[9],
            "invited_suppliers": [
                {"supplier_id": i[0], "supplier_name": i[1],
                 "qualification_status": i[2], "invited_at": i[3]} for i in invitations
            ],
            "quotes": quote_list,
            "comparable_quote_count": len(comparable),
            "comparison_basis": "Only currently approved invited suppliers with unexpired quotes, matching RFQ currency and minimum order quantity not exceeding requested quantity. Prices exclude unrecorded freight, tax, rebates and other landed costs.",
        }

    def award_rfq_quote(self, claims: dict, org_id: str, rfq_id: str, quote_id: str, order_id: str) -> str:
        """Convert a selected valid quote into a draft PO; separate approval remains mandatory."""
        org_id = self._tenant(claims, org_id, "procurement:manage")
        rfq_id = _identifier(rfq_id, "RFQ id")
        quote_id = _identifier(quote_id, "quote id")
        order_id = _identifier(order_id, "purchase order id")
        with self._transaction():
            rfq = self.conn.execute(
                """SELECT product_id,requested_quantity,currency,status,closing_date
                   FROM procurement_rfqs WHERE id=? AND org_id=?""",
                (rfq_id, org_id),
            ).fetchone()
            if not rfq:
                raise BusinessError("unknown RFQ")
            if rfq[3] != "open" or rfq[4] < date.today().isoformat():
                raise BusinessError("only open, unexpired RFQs can be awarded")
            quote = self.conn.execute(
                """SELECT q.supplier_id,q.unit_price_minor,q.currency,q.minimum_order_quantity,
                          q.lead_time_days,q.valid_until,s.qualification_status
                   FROM procurement_rfq_quotes q
                   JOIN suppliers s ON s.id=q.supplier_id AND s.org_id=q.org_id
                   JOIN procurement_rfq_invitations i
                     ON i.rfq_id=q.rfq_id AND i.supplier_id=q.supplier_id AND i.org_id=q.org_id
                   WHERE q.id=? AND q.rfq_id=? AND q.org_id=?""",
                (quote_id, rfq_id, org_id),
            ).fetchone()
            if not quote:
                raise BusinessError("quote not found for this RFQ")
            if quote[6] != "approved":
                raise BusinessError("supplier is no longer approved")
            if quote[2] != rfq[2] or quote[3] > rfq[1]:
                raise BusinessError("quote currency or minimum order quantity is incompatible with RFQ")
            if quote[5] < date.today().isoformat():
                raise BusinessError("quote has expired")
            now = time.time()
            self.conn.execute(
                """INSERT INTO purchase_orders
                   (id,org_id,supplier_id,currency,created_by,created_at,expected_delivery_date)
                   VALUES(?,?,?,?,?,?,?)""",
                (order_id, org_id, quote[0], quote[2], claims["sub"], now,
                 (date.today() + timedelta(days=quote[4])).isoformat()),
            )
            line_id = secrets.token_hex(12)
            self.conn.execute(
                """INSERT INTO purchase_order_lines
                   (id,org_id,purchase_order_id,product_id,ordered_quantity,unit_price_minor)
                   VALUES(?,?,?,?,?,?)""",
                (line_id, org_id, order_id, rfq[0], rfq[1], quote[1]),
            )
            self.conn.execute(
                "UPDATE procurement_rfq_quotes SET status=CASE WHEN id=? THEN 'selected' ELSE 'not_selected' END WHERE rfq_id=? AND org_id=?",
                (quote_id, rfq_id, org_id),
            )
            self.conn.execute(
                "UPDATE procurement_rfqs SET status='awarded',awarded_quote_id=?,purchase_order_id=? WHERE id=? AND org_id=?",
                (quote_id, order_id, rfq_id, org_id),
            )
            self.ledger.append(
                claims["sub"], "procurement.rfq.award", rfq_id,
                {"org": org_id, "quote": quote_id, "supplier": quote[0],
                 "purchase_order": order_id, "purchase_order_status": "draft",
                 "separate_approval_required": True},
            )
        return order_id
