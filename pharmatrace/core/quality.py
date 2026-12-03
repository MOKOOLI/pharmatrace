"""Returns, quarantine intake and batch-recall workflows for a single tenant."""
from __future__ import annotations

import secrets
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager

from .business import BusinessCore, BusinessError, _identifier, _positive_quantity
from .security import require

QUALITY_SCHEMA = """
CREATE TABLE IF NOT EXISTS recall_cases (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL REFERENCES organizations(id),
    reason TEXT NOT NULL,
    severity TEXT NOT NULL CHECK (severity IN ('low','moderate','high','critical')),
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','contained','closed')),
    created_by TEXT NOT NULL,
    created_at REAL NOT NULL,
    closed_at REAL,
    UNIQUE(id, org_id)
);
CREATE TABLE IF NOT EXISTS recall_batches (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    recall_id TEXT NOT NULL,
    batch_id TEXT NOT NULL,
    added_at REAL NOT NULL,
    UNIQUE(org_id, recall_id, batch_id),
    FOREIGN KEY(recall_id, org_id) REFERENCES recall_cases(id, org_id),
    FOREIGN KEY(batch_id, org_id) REFERENCES batches(id, org_id)
);
CREATE TABLE IF NOT EXISTS recall_customer_response_events (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    recall_id TEXT NOT NULL,
    customer_id TEXT NOT NULL,
    batch_id TEXT NOT NULL,
    response_status TEXT NOT NULL CHECK (response_status IN (
      'acknowledged','unable_to_contact','no_stock','quarantined',
      'return_initiated','reported_destroyed'
    )),
    quantity_on_hand INTEGER NOT NULL DEFAULT 0 CHECK (quantity_on_hand >= 0),
    quantity_quarantined INTEGER NOT NULL DEFAULT 0 CHECK (
      quantity_quarantined >= 0 AND quantity_quarantined <= quantity_on_hand
    ),
    quantity_return_initiated INTEGER NOT NULL DEFAULT 0 CHECK (quantity_return_initiated >= 0),
    quantity_reported_destroyed INTEGER NOT NULL DEFAULT 0 CHECK (quantity_reported_destroyed >= 0),
    evidence_reference TEXT,
    notes TEXT NOT NULL DEFAULT '',
    idempotency_key TEXT NOT NULL,
    recorded_by TEXT NOT NULL,
    recorded_at REAL NOT NULL,
    UNIQUE(org_id, idempotency_key),
    FOREIGN KEY(recall_id, org_id) REFERENCES recall_cases(id, org_id),
    FOREIGN KEY(customer_id, org_id) REFERENCES customers(id, org_id),
    FOREIGN KEY(batch_id, org_id) REFERENCES batches(id, org_id)
);
CREATE INDEX IF NOT EXISTS idx_recall_response_latest
    ON recall_customer_response_events(org_id, recall_id, customer_id, batch_id, recorded_at);
CREATE TABLE IF NOT EXISTS customer_returns (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL REFERENCES organizations(id),
    customer_id TEXT NOT NULL,
    sales_order_id TEXT NOT NULL,
    sales_order_line_id TEXT NOT NULL,
    batch_id TEXT NOT NULL,
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending_inspection'
      CHECK (status IN ('pending_inspection','quarantined','rejected')),
    received_by TEXT NOT NULL,
    reviewed_by TEXT,
    created_at REAL NOT NULL,
    reviewed_at REAL,
    UNIQUE(id, org_id),
    FOREIGN KEY(customer_id, org_id) REFERENCES customers(id, org_id),
    FOREIGN KEY(sales_order_id, org_id) REFERENCES sales_orders(id, org_id),
    FOREIGN KEY(sales_order_line_id, org_id) REFERENCES sales_order_lines(id, org_id),
    FOREIGN KEY(batch_id, org_id) REFERENCES batches(id, org_id)
);
CREATE INDEX IF NOT EXISTS idx_recall_batches_batch ON recall_batches(org_id, batch_id);
CREATE INDEX IF NOT EXISTS idx_returns_batch ON customer_returns(org_id, batch_id, status);
"""


class QualityCore:
    def __init__(self, conn: sqlite3.Connection, ledger, inventory: BusinessCore):
        self.conn = conn
        self.ledger = ledger
        self.inventory = inventory
        self.conn.executescript(QUALITY_SCHEMA)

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

    def create_recall(self, claims: dict, org_id: str, recall_id: str,
                      batch_ids: list[str], reason: str, severity: str = "high") -> None:
        org_id = self._tenant(claims, org_id, "recall:manage")
        recall_id = _identifier(recall_id, "recall id")
        if not isinstance(batch_ids, list) or not 1 <= len(batch_ids) <= 500:
            raise BusinessError("recall must include 1 to 500 batches")
        if not isinstance(reason, str) or not reason.strip() or len(reason.strip()) > 1000:
            raise BusinessError("recall reason is required (max 1000 characters)")
        if severity not in {"low", "moderate", "high", "critical"}:
            raise BusinessError("unsupported recall severity")
        normalized = list(dict.fromkeys(_identifier(item, "batch id") for item in batch_ids))
        if len(normalized) != len(batch_ids):
            raise BusinessError("duplicate batch in recall")
        with self._transaction():
            batch_statuses = {}
            for batch_id in normalized:
                row = self.conn.execute(
                    "SELECT status FROM batches WHERE id=? AND org_id=?", (batch_id, org_id)
                ).fetchone()
                if not row:
                    raise BusinessError("recall batch not found in this organization")
                if row[0] in {"blocked", "expired"}:
                    raise BusinessError("blocked or expired batches cannot enter a new recall")
                batch_statuses[batch_id] = row[0]
            self.conn.execute(
                "INSERT INTO recall_cases(id,org_id,reason,severity,created_by,created_at) VALUES(?,?,?,?,?,?)",
                (recall_id, org_id, reason.strip(), severity, claims["sub"], time.time()),
            )
            for batch_id in normalized:
                self.conn.execute(
                    "INSERT INTO recall_batches(id,org_id,recall_id,batch_id,added_at) VALUES(?,?,?,?,?)",
                    (secrets.token_hex(12), org_id, recall_id, batch_id, time.time()),
                )
                if batch_statuses[batch_id] == "released":
                    self.conn.execute(
                        "UPDATE batches SET status='recalled' WHERE id=? AND org_id=?",
                        (batch_id, org_id),
                    )
                    self.ledger.append(claims["sub"], "batch.status", batch_id,
                                       {"org": org_id, "from": "released", "to": "recalled"})
                elif batch_statuses[batch_id] == "recalled":
                    pass
                # Quarantined stock remains quarantined: it is already non-saleable.
            self.ledger.append(claims["sub"], "quality.recall.create", recall_id,
                               {"org": org_id, "batch_count": len(normalized), "severity": severity})
    
    def recall_report(self, claims: dict, org_id: str, recall_id: str) -> dict:
        org_id = self._tenant(claims, org_id, "recall:read")
        recall_id = _identifier(recall_id, "recall id")
        recall = self.conn.execute(
            "SELECT reason,severity,status,created_at FROM recall_cases WHERE id=? AND org_id=?",
            (recall_id, org_id),
        ).fetchone()
        if not recall:
            raise BusinessError("unknown recall")
        rows = self.conn.execute(
            """SELECT rb.batch_id, b.lot, b.expiry, so.id, so.customer_id,
                      SUM(sfl.quantity), MAX(sf.fulfilled_at)
               FROM recall_batches rb
               JOIN batches b ON b.id=rb.batch_id AND b.org_id=rb.org_id
               LEFT JOIN sales_fulfillment_lines sfl
                 ON sfl.batch_id=rb.batch_id AND sfl.org_id=rb.org_id
               LEFT JOIN sales_fulfillments sf
                 ON sf.id=sfl.fulfillment_id AND sf.org_id=sfl.org_id
               LEFT JOIN sales_orders so
                 ON so.id=sf.sales_order_id AND so.org_id=sf.org_id
               WHERE rb.recall_id=? AND rb.org_id=?
               GROUP BY rb.batch_id,b.lot,b.expiry,so.id,so.customer_id
               ORDER BY rb.batch_id,so.customer_id""",
            (recall_id, org_id),
        ).fetchall()
        shipments = [
            {"batch_id": r[0], "lot": r[1], "expiry": r[2], "sales_order_id": r[3],
             "customer_id": r[4], "quantity_shipped": r[5] or 0, "last_fulfilled_at": r[6]}
            for r in rows if r[3] is not None
        ]
        response_rows = self.conn.execute(
            """SELECT r.id,r.customer_id,r.batch_id,r.response_status,
                      r.quantity_on_hand,r.quantity_quarantined,
                      r.quantity_return_initiated,r.quantity_reported_destroyed,
                      r.evidence_reference,r.notes,r.recorded_by,r.recorded_at
               FROM recall_customer_response_events r
               WHERE r.org_id=? AND r.recall_id=?
                 AND r.id=(
                   SELECT latest.id FROM recall_customer_response_events latest
                   WHERE latest.org_id=r.org_id AND latest.recall_id=r.recall_id
                     AND latest.customer_id=r.customer_id AND latest.batch_id=r.batch_id
                   ORDER BY latest.recorded_at DESC,latest.id DESC LIMIT 1
                 )
               ORDER BY r.customer_id,r.batch_id""",
            (org_id, recall_id),
        ).fetchall()
        response_keys = (
            "id", "customer_id", "batch_id", "response_status", "quantity_on_hand",
            "quantity_quarantined", "quantity_return_initiated",
            "quantity_reported_destroyed", "evidence_reference", "notes",
            "recorded_by", "recorded_at",
        )
        customer_responses = [dict(zip(response_keys, row)) for row in response_rows]
        response_by_pair = {
            (item["customer_id"], item["batch_id"]): item for item in customer_responses
        }
        affected_pairs = {(r[4], r[0]) for r in rows if r[3] is not None}
        responded_pairs = set(response_by_pair).intersection(affected_pairs)
        pending_pairs = sorted(affected_pairs - responded_pairs)
        status_counts = {}
        for item in customer_responses:
            if (item["customer_id"], item["batch_id"]) in affected_pairs:
                status_counts[item["response_status"]] = status_counts.get(item["response_status"], 0) + 1
        for shipment in shipments:
            shipment["customer_response"] = response_by_pair.get(
                (shipment["customer_id"], shipment["batch_id"])
            )
        batches = self.conn.execute(
            "SELECT batch_id FROM recall_batches WHERE recall_id=? AND org_id=? ORDER BY batch_id",
            (recall_id, org_id),
        ).fetchall()
        affected_count = len(affected_pairs)
        response_count = len(responded_pairs)
        return {
            "id": recall_id, "reason": recall[0], "severity": recall[1],
            "status": recall[2], "created_at": recall[3],
            "batches": [r[0] for r in batches], "affected_shipments": shipments,
            "customer_responses": customer_responses,
            "response_coverage": {
                "affected_customer_batches": affected_count,
                "response_recorded_customer_batches": response_count,
                "pending_customer_batches": [
                    {"customer_id": customer_id, "batch_id": batch_id}
                    for customer_id, batch_id in pending_pairs
                ],
                "coverage_percent": round(response_count * 100 / affected_count, 1) if affected_count else None,
                "latest_status_counts": status_counts,
                "scope_note": "Coverage measures response records against distinct customer/batch pairs in this tenant's recorded shipments. It does not prove that a notice was delivered or that reported stock dispositions were independently verified.",
            },
        }

    def record_customer_recall_response(
        self, claims: dict, org_id: str, recall_id: str, customer_id: str,
        batch_id: str, response_status: str, quantity_on_hand: int = 0,
        quantity_quarantined: int = 0, quantity_return_initiated: int = 0,
        quantity_reported_destroyed: int = 0, evidence_reference: str | None = None,
        notes: str = "", idempotency_key: str = "",
    ) -> str:
        """Append a tenant-operator-recorded customer response to a batch recall."""
        org_id = self._tenant(claims, org_id, "recall:respond")
        recall_id = _identifier(recall_id, "recall id")
        customer_id = _identifier(customer_id, "customer id")
        batch_id = _identifier(batch_id, "batch id")
        idempotency_key = _identifier(idempotency_key, "idempotency key")
        statuses = {
            "acknowledged", "unable_to_contact", "no_stock",
            "quarantined", "return_initiated", "reported_destroyed",
        }
        if response_status not in statuses:
            raise BusinessError("unsupported customer recall response status")
        quantities = {
            "quantity_on_hand": quantity_on_hand,
            "quantity_quarantined": quantity_quarantined,
            "quantity_return_initiated": quantity_return_initiated,
            "quantity_reported_destroyed": quantity_reported_destroyed,
        }
        for label, value in quantities.items():
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 1_000_000:
                raise BusinessError(f"{label} must be an integer between 0 and 1000000")
        if quantity_quarantined > quantity_on_hand:
            raise BusinessError("quarantined quantity cannot exceed customer-reported on-hand quantity")
        if not isinstance(notes, str) or len(notes.strip()) > 1000:
            raise BusinessError("notes must be at most 1000 characters")
        notes = notes.strip()
        if evidence_reference is not None:
            if not isinstance(evidence_reference, str) or not evidence_reference.strip() or len(evidence_reference.strip()) > 160:
                raise BusinessError("evidence reference must be 1 to 160 characters")
            evidence_reference = evidence_reference.strip()
        has_quantities = any(quantities.values())
        if has_quantities and not evidence_reference:
            raise BusinessError("an evidence reference is required when recording stock or disposition quantities")
        if response_status == "unable_to_contact" and has_quantities:
            raise BusinessError("unable_to_contact cannot include customer-reported quantities")
        if response_status == "no_stock" and has_quantities:
            raise BusinessError("no_stock requires all reported quantities to be zero")
        if response_status == "quarantined" and quantity_quarantined == 0:
            raise BusinessError("quarantined status requires a positive quarantined quantity")
        if response_status == "return_initiated" and quantity_return_initiated == 0:
            raise BusinessError("return_initiated status requires a positive return quantity")
        if response_status == "reported_destroyed" and quantity_reported_destroyed == 0:
            raise BusinessError("reported_destroyed status requires a positive destroyed quantity")
        if response_status == "reported_destroyed" and not evidence_reference:
            raise BusinessError("reported destruction requires an evidence reference")

        expected = (
            customer_id, batch_id, response_status, quantity_on_hand,
            quantity_quarantined, quantity_return_initiated,
            quantity_reported_destroyed, evidence_reference, notes,
        )
        with self._transaction():
            prior = self.conn.execute(
                """SELECT id,customer_id,batch_id,response_status,quantity_on_hand,
                          quantity_quarantined,quantity_return_initiated,
                          quantity_reported_destroyed,evidence_reference,notes
                   FROM recall_customer_response_events
                   WHERE org_id=? AND idempotency_key=?""",
                (org_id, idempotency_key),
            ).fetchone()
            if prior:
                if tuple(prior[1:]) != expected:
                    raise BusinessError("idempotency key was already used with a different recall response")
                return prior[0]

            recall = self.conn.execute(
                "SELECT status FROM recall_cases WHERE id=? AND org_id=?",
                (recall_id, org_id),
            ).fetchone()
            if not recall:
                raise BusinessError("unknown recall")
            if recall[0] == "closed":
                raise BusinessError("closed recalls cannot accept new customer responses")

            shipped = self.conn.execute(
                """SELECT COALESCE(SUM(sfl.quantity),0)
                   FROM recall_batches rb
                   JOIN sales_fulfillment_lines sfl
                     ON sfl.batch_id=rb.batch_id AND sfl.org_id=rb.org_id
                   JOIN sales_fulfillments sf
                     ON sf.id=sfl.fulfillment_id AND sf.org_id=sfl.org_id
                   JOIN sales_orders so
                     ON so.id=sf.sales_order_id AND so.org_id=sf.org_id
                   WHERE rb.recall_id=? AND rb.org_id=?
                     AND rb.batch_id=? AND so.customer_id=?""",
                (recall_id, org_id, batch_id, customer_id),
            ).fetchone()[0]
            if shipped <= 0:
                raise BusinessError("customer has no recorded shipment of this recalled batch")
            accounted = quantity_on_hand + quantity_return_initiated + quantity_reported_destroyed
            if accounted > shipped:
                raise BusinessError("reported on-hand, return and destruction quantities exceed recorded shipped quantity")

            response_id = secrets.token_hex(16)
            now = time.time()
            self.conn.execute(
                """INSERT INTO recall_customer_response_events
                   (id,org_id,recall_id,customer_id,batch_id,response_status,
                    quantity_on_hand,quantity_quarantined,quantity_return_initiated,
                    quantity_reported_destroyed,evidence_reference,notes,
                    idempotency_key,recorded_by,recorded_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (response_id, org_id, recall_id, customer_id, batch_id, response_status,
                 quantity_on_hand, quantity_quarantined, quantity_return_initiated,
                 quantity_reported_destroyed, evidence_reference, notes,
                 idempotency_key, claims["sub"], now),
            )
            self.ledger.append(
                claims["sub"], "quality.recall.customer_response", response_id,
                {"org": org_id, "recall": recall_id, "customer": customer_id,
                 "batch": batch_id, "status": response_status,
                 "quantity_on_hand": quantity_on_hand,
                 "quantity_quarantined": quantity_quarantined,
                 "quantity_return_initiated": quantity_return_initiated,
                 "quantity_reported_destroyed": quantity_reported_destroyed,
                 "evidence_reference": evidence_reference},
            )
            return response_id

    def recall_customer_response_history(self, claims: dict, org_id: str, recall_id: str) -> dict:
        org_id = self._tenant(claims, org_id, "recall:read")
        recall_id = _identifier(recall_id, "recall id")
        if not self.conn.execute(
            "SELECT 1 FROM recall_cases WHERE id=? AND org_id=?", (recall_id, org_id)
        ).fetchone():
            raise BusinessError("unknown recall")
        rows = self.conn.execute(
            """SELECT id,customer_id,batch_id,response_status,quantity_on_hand,
                      quantity_quarantined,quantity_return_initiated,
                      quantity_reported_destroyed,evidence_reference,notes,
                      recorded_by,recorded_at
               FROM recall_customer_response_events
               WHERE org_id=? AND recall_id=?
               ORDER BY recorded_at,id""",
            (org_id, recall_id),
        ).fetchall()
        keys = (
            "id", "customer_id", "batch_id", "response_status", "quantity_on_hand",
            "quantity_quarantined", "quantity_return_initiated",
            "quantity_reported_destroyed", "evidence_reference", "notes",
            "recorded_by", "recorded_at",
        )
        return {"recall_id": recall_id, "events": [dict(zip(keys, row)) for row in rows]}

    def register_customer_return(self, claims: dict, org_id: str, return_id: str,
                                 sales_order_id: str, sales_order_line_id: str,
                                 batch_id: str, quantity: int, reason: str) -> None:
        org_id = self._tenant(claims, org_id, "returns:manage")
        return_id = _identifier(return_id, "return id")
        sales_order_id = _identifier(sales_order_id, "sales order id")
        sales_order_line_id = _identifier(sales_order_line_id, "sales order line id")
        batch_id = _identifier(batch_id, "batch id")
        quantity = _positive_quantity(quantity)
        if not isinstance(reason, str) or not reason.strip() or len(reason.strip()) > 500:
            raise BusinessError("return reason is required (max 500 characters)")
        with self._transaction():
            line = self.conn.execute(
                """SELECT so.customer_id, sol.product_id
                   FROM sales_order_lines sol
                   JOIN sales_orders so ON so.id=sol.sales_order_id AND so.org_id=sol.org_id
                   WHERE sol.id=? AND sol.sales_order_id=? AND sol.org_id=?""",
                (sales_order_line_id, sales_order_id, org_id),
            ).fetchone()
            if not line:
                raise BusinessError("sales order line not found")
            batch = self.conn.execute(
                "SELECT product_id FROM batches WHERE id=? AND org_id=?", (batch_id, org_id)
            ).fetchone()
            if not batch or batch[0] != line[1]:
                raise BusinessError("returned batch does not match the ordered product")
            shipped = self.conn.execute(
                """SELECT COALESCE(SUM(quantity),0) FROM sales_fulfillment_lines
                   WHERE sales_order_line_id=? AND batch_id=? AND org_id=?""",
                (sales_order_line_id, batch_id, org_id),
            ).fetchone()[0]
            previously_returned = self.conn.execute(
                """SELECT COALESCE(SUM(quantity),0) FROM customer_returns
                   WHERE sales_order_line_id=? AND batch_id=? AND org_id=?""",
                (sales_order_line_id, batch_id, org_id),
            ).fetchone()[0]
            if quantity > shipped - previously_returned:
                raise BusinessError("return quantity exceeds shipped, not-yet-returned quantity")
            self.conn.execute(
                """INSERT INTO customer_returns
                   (id,org_id,customer_id,sales_order_id,sales_order_line_id,batch_id,
                    quantity,reason,received_by,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (return_id, org_id, line[0], sales_order_id, sales_order_line_id,
                 batch_id, quantity, reason.strip(), claims["sub"], time.time()),
            )
            self.ledger.append(claims["sub"], "quality.return.receive", return_id,
                               {"org": org_id, "batch": batch_id, "quantity": quantity,
                                "sales_order": sales_order_id})

    def review_customer_return(self, claims: dict, org_id: str, return_id: str,
                               decision: str) -> None:
        org_id = self._tenant(claims, org_id, "returns:review")
        return_id = _identifier(return_id, "return id")
        if decision not in {"quarantined", "rejected"}:
            raise BusinessError("return decision must be quarantined or rejected")
        with self._transaction():
            row = self.conn.execute(
                "SELECT status,batch_id,quantity FROM customer_returns WHERE id=? AND org_id=?",
                (return_id, org_id),
            ).fetchone()
            if not row:
                raise BusinessError("unknown customer return")
            if row[0] != "pending_inspection":
                raise BusinessError("only pending returns can be reviewed")
            self.conn.execute(
                "UPDATE customer_returns SET status=?,reviewed_by=?,reviewed_at=? WHERE id=? AND org_id=?",
                (decision, claims["sub"], time.time(), return_id, org_id),
            )
            self.ledger.append(claims["sub"], "quality.return.review", return_id,
                               {"org": org_id, "batch": row[1], "quantity": row[2],
                                "decision": decision})

    def return_record(self, claims: dict, org_id: str, return_id: str) -> dict:
        org_id = self._tenant(claims, org_id, "returns:read")
        return_id = _identifier(return_id, "return id")
        row = self.conn.execute(
            """SELECT id,customer_id,sales_order_id,sales_order_line_id,batch_id,
                      quantity,reason,status,received_by,reviewed_by,created_at,reviewed_at
               FROM customer_returns WHERE id=? AND org_id=?""",
            (return_id, org_id),
        ).fetchone()
        if not row:
            raise BusinessError("unknown customer return")
        keys = ("id","customer_id","sales_order_id","sales_order_line_id","batch_id",
                "quantity","reason","status","received_by","reviewed_by","created_at","reviewed_at")
        return dict(zip(keys, row))
