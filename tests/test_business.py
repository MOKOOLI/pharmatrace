import unittest
from datetime import date, timedelta

from pharmatrace.core.business import BusinessCore, BusinessError
from pharmatrace.core.security import AuthError, Role
from pharmatrace.core.service import TraceService
from tests.helpers import claims


class TestBusinessCore(unittest.TestCase):
    def setUp(self):
        self.trace = TraceService()
        self.core = BusinessCore(self.trace.conn, self.trace.ledger)
        self.core.provision_organization("DIST-A", "Distributor A", "distributor")
        self.core.provision_organization("DIST-B", "Distributor B", "distributor")
        self.actor = claims(Role.DISTRIBUTOR, "DIST-A", "operator-a")
        self.other = claims(Role.DISTRIBUTOR, "DIST-B", "operator-b")
        self.quality = claims(Role.REGULATOR, "DIST-A", "quality-officer")
        self.core.create_site(self.actor, "DIST-A", "SITE-1", "MAIN", "Main facility", "warehouse")
        self.core.create_warehouse(self.actor, "DIST-A", "WH-1", "SITE-1", "CENTRAL", "Central warehouse")
        self.core.register_product(
            self.actor, "DIST-A", "PROD-1", "05012345678900",
            "Amoxicillin 500 mg", "500 mg", "capsule", "Example Pharma",
        )
        self.expiry_soon = (date.today() + timedelta(days=10)).isoformat()
        self.expiry_later = (date.today() + timedelta(days=60)).isoformat()
        self.core.create_batch(self.actor, "DIST-A", "BATCH-1", "PROD-1", "LOT-OLD", self.expiry_soon)
        self.core.create_batch(self.actor, "DIST-A", "BATCH-2", "PROD-1", "LOT-NEW", self.expiry_later)
        self.core.set_batch_status(self.quality, "DIST-A", "BATCH-1", "released")
        self.core.set_batch_status(self.quality, "DIST-A", "BATCH-2", "released")


    def test_purchase_order_requires_qualified_supplier_and_two_person_approval(self):
        self.core.register_supplier(
            self.actor, "DIST-A", "SUP-1", "Trusted API Supplier", "LIC-2026-001"
        )
        with self.assertRaises(BusinessError):
            self.core.create_purchase_order(
                self.actor, "DIST-A", "PO-NEW", "SUP-1",
                [{"product_id": "PROD-1", "quantity": 20, "unit_price_minor": 1250}],
            )
        self.core.qualify_supplier(self.quality, "DIST-A", "SUP-1", "approved")
        self.core.create_purchase_order(
            self.actor, "DIST-A", "PO-NEW", "SUP-1",
            [{"product_id": "PROD-1", "quantity": 20, "unit_price_minor": 1250}],
        )
        with self.assertRaises(BusinessError):
            self.core.approve_purchase_order(self.actor, "DIST-A", "PO-NEW")
        approver = claims(Role.DISTRIBUTOR, "DIST-A", "approver-b")
        self.core.approve_purchase_order(approver, "DIST-A", "PO-NEW")
        order = self.core.purchase_order(self.actor, "DIST-A", "PO-NEW")
        self.assertEqual(order["status"], "approved")
        self.assertEqual(order["lines"][0]["ordered_quantity"], 20)

    def test_purchase_receipt_creates_quarantined_batch_and_is_idempotent(self):
        self.core.register_supplier(self.actor, "DIST-A", "SUP-2", "Qualified Supplier")
        self.core.qualify_supplier(self.quality, "DIST-A", "SUP-2", "approved")
        self.core.create_purchase_order(
            self.actor, "DIST-A", "PO-REC", "SUP-2",
            [{"product_id": "PROD-1", "quantity": 20, "unit_price_minor": 2500}],
        )
        self.core.approve_purchase_order(
            claims(Role.DISTRIBUTOR, "DIST-A", "approver-c"), "DIST-A", "PO-REC"
        )
        line_id = self.core.purchase_order(self.actor, "DIST-A", "PO-REC")["lines"][0]["id"]
        expiry = (date.today() + timedelta(days=120)).isoformat()
        receipt1 = self.core.receive_purchase_order_line(
            self.actor, "DIST-A", "PO-REC", line_id, "WH-1", "BATCH-PO",
            "LOT-PO", expiry, 12, "po-rec-001",
        )
        receipt2 = self.core.receive_purchase_order_line(
            self.actor, "DIST-A", "PO-REC", line_id, "WH-1", "BATCH-PO",
            "LOT-PO", expiry, 12, "po-rec-001",
        )
        self.assertEqual(receipt1, receipt2)
        order = self.core.purchase_order(self.actor, "DIST-A", "PO-REC")
        self.assertEqual(order["status"], "partially_received")
        self.assertEqual(order["lines"][0]["received_quantity"], 12)
        batch = self.trace.conn.execute(
            "SELECT status FROM batches WHERE id='BATCH-PO'"
        ).fetchone()
        self.assertEqual(batch[0], "quarantine")
        with self.assertRaises(BusinessError):
            self.core.receive_purchase_order_line(
                self.actor, "DIST-A", "PO-REC", line_id, "WH-1", "BATCH-PO",
                "LOT-PO", expiry, 9, "po-rec-over",
            )

    def test_supplier_qualification_is_regulator_controlled(self):
        self.core.register_supplier(self.actor, "DIST-A", "SUP-3", "Pending Supplier")
        with self.assertRaises(AuthError):
            self.core.qualify_supplier(self.actor, "DIST-A", "SUP-3", "approved")

    def test_receipt_is_atomic_and_idempotent(self):
        first = self.core.receive_stock(
            self.actor, "DIST-A", "WH-1", "BATCH-1", 50, "PO-100", "receipt-100"
        )
        second = self.core.receive_stock(
            self.actor, "DIST-A", "WH-1", "BATCH-1", 50, "PO-100", "receipt-100"
        )
        self.assertEqual(first, second)
        inventory = self.core.inventory(self.actor, "DIST-A", "WH-1")
        self.assertEqual(inventory[0]["on_hand"], 50)
        self.assertEqual(self.trace.ledger.verify().ok, True)

    def test_fefo_dispatch_consumes_earliest_expiry_first(self):
        self.core.receive_stock(self.actor, "DIST-A", "WH-1", "BATCH-1", 5, "PO-1", "r-1")
        self.core.receive_stock(self.actor, "DIST-A", "WH-1", "BATCH-2", 10, "PO-2", "r-2")
        result = self.core.dispatch_fefo(
            self.actor, "DIST-A", "WH-1", "PROD-1", 7, "SO-77", "fefo-77"
        )
        self.assertEqual([(r["batch_id"], r["quantity"]) for r in result],
                         [("BATCH-1", 5), ("BATCH-2", 2)])
        again = self.core.dispatch_fefo(
            self.actor, "DIST-A", "WH-1", "PROD-1", 7, "SO-77", "fefo-77"
        )
        self.assertEqual(result, again)
        stock = {r["batch_id"]: r["on_hand"] for r in self.core.inventory(self.actor, "DIST-A")}
        self.assertEqual(stock, {"BATCH-1": 0, "BATCH-2": 8})

    def test_cross_tenant_access_denied(self):
        with self.assertRaises(AuthError):
            self.core.inventory(self.other, "DIST-A")
        with self.assertRaises(AuthError):
            self.core.receive_stock(
                self.other, "DIST-A", "WH-1", "BATCH-1", 1, "PO-X", "cross-tenant"
            )

    def test_insufficient_dispatch_rolls_back_without_ledger_event(self):
        before = self.trace.conn.execute("SELECT COUNT(*) FROM ledger").fetchone()[0]
        with self.assertRaises(BusinessError):
            self.core.dispatch_stock(
                self.actor, "DIST-A", "WH-1", "BATCH-1", 1, "SO-1", "dispatch-empty"
            )
        after = self.trace.conn.execute("SELECT COUNT(*) FROM ledger").fetchone()[0]
        self.assertEqual(before, after)
        self.assertTrue(self.trace.ledger.verify().ok)

    def test_distributor_cannot_self_release_batch(self):
        with self.assertRaises(AuthError):
            self.core.create_batch(
                self.actor, "DIST-A", "BATCH-SELF", "PROD-1", "LOT-SELF", self.expiry_later, "released"
            )

    def test_recalled_batch_cannot_be_released_again(self):
        self.core.set_batch_status(self.actor, "DIST-A", "BATCH-1", "recalled")
        with self.assertRaises(BusinessError):
            self.core.set_batch_status(self.quality, "DIST-A", "BATCH-1", "released")

    def test_quarantined_batch_cannot_be_received(self):
        self.core.create_batch(
            self.actor, "DIST-A", "BATCH-Q", "PROD-1", "LOT-Q", self.expiry_later, "quarantine"
        )
        with self.assertRaises(BusinessError):
            self.core.receive_stock(
                self.actor, "DIST-A", "WH-1", "BATCH-Q", 3, "PO-Q", "receipt-q"
            )

    def test_recalled_batch_excluded_from_fefo(self):
        self.core.receive_stock(self.actor, "DIST-A", "WH-1", "BATCH-1", 5, "PO-1", "r-1")
        self.core.receive_stock(self.actor, "DIST-A", "WH-1", "BATCH-2", 5, "PO-2", "r-2")
        self.core.set_batch_status(self.actor, "DIST-A", "BATCH-1", "recalled")
        result = self.core.dispatch_fefo(
            self.actor, "DIST-A", "WH-1", "PROD-1", 3, "SO-2", "fefo-2"
        )
        self.assertEqual([(r["batch_id"], r["quantity"]) for r in result], [("BATCH-2", 3)])

    def test_expiry_report_returns_stock_at_risk(self):
        self.core.receive_stock(self.actor, "DIST-A", "WH-1", "BATCH-1", 12, "PO-1", "r-1")
        report = self.core.expiry_report(self.actor, "DIST-A", within_days=30)
        self.assertEqual(len(report), 1)
        self.assertEqual(report[0]["batch_id"], "BATCH-1")
        self.assertFalse(report[0]["expired"])

    def test_invalid_gtin_check_digit_rejected(self):
        with self.assertRaises(BusinessError):
            self.core.register_product(
                self.actor, "DIST-A", "PROD-BAD", "05012345678901", "Invalid GTIN"
            )

    def test_bad_expiry_date_rejected(self):
        with self.assertRaises(BusinessError):
            self.core.create_batch(
                self.actor, "DIST-A", "BATCH-BAD", "PROD-1", "LOT-BAD", "2030-02-31", "released"
            )


if __name__ == "__main__":
    unittest.main()
