import unittest
from datetime import date, timedelta

from pharmatrace.core.business import BusinessCore, BusinessError
from pharmatrace.core.sales import SalesCore
from pharmatrace.core.security import AuthError, Role
from pharmatrace.core.service import TraceService
from tests.helpers import claims


class TestSalesCore(unittest.TestCase):
    def setUp(self):
        self.trace = TraceService()
        self.inventory = BusinessCore(self.trace.conn, self.trace.ledger)
        self.sales = SalesCore(self.trace.conn, self.trace.ledger, self.inventory)
        self.inventory.provision_organization("DIST-SALES", "Sales Distributor", "distributor")
        self.actor = claims(Role.DISTRIBUTOR, "DIST-SALES", "sales-operator")
        self.quality = claims(Role.REGULATOR, "DIST-SALES", "quality-officer")
        self.inventory.create_site(self.actor, "DIST-SALES", "SITE-S", "MAIN", "Main site", "warehouse")
        self.inventory.create_warehouse(self.actor, "DIST-SALES", "WH-S", "SITE-S", "CENTRAL", "Central")
        self.inventory.register_product(
            self.actor, "DIST-SALES", "PROD-S", "05012345678900", "Amoxicillin 500 mg"
        )
        soon = (date.today() + timedelta(days=10)).isoformat()
        later = (date.today() + timedelta(days=80)).isoformat()
        self.inventory.create_batch(self.actor, "DIST-SALES", "BATCH-S1", "PROD-S", "LOT-S1", soon)
        self.inventory.create_batch(self.actor, "DIST-SALES", "BATCH-S2", "PROD-S", "LOT-S2", later)
        self.inventory.set_batch_status(self.quality, "DIST-SALES", "BATCH-S1", "released")
        self.inventory.set_batch_status(self.quality, "DIST-SALES", "BATCH-S2", "released")
        self.inventory.receive_stock(self.actor, "DIST-SALES", "WH-S", "BATCH-S1", 4, "OPEN-1", "open-sales-1")
        self.inventory.receive_stock(self.actor, "DIST-SALES", "WH-S", "BATCH-S2", 8, "OPEN-2", "open-sales-2")

    def _approved_order(self, order_id="SO-S1", quantity=7):
        self.sales.register_customer(self.actor, "DIST-SALES", "CUST-S1", "Community Pharmacy")
        self.sales.create_sales_order(
            self.actor, "DIST-SALES", order_id, "CUST-S1",
            [{"product_id": "PROD-S", "quantity": quantity, "unit_price_minor": 320}],
        )
        approver = claims(Role.DISTRIBUTOR, "DIST-SALES", "sales-approver")
        self.sales.approve_sales_order(approver, "DIST-SALES", order_id)

    def test_sales_order_approval_fefo_fulfilment_and_idempotency(self):
        self._approved_order()
        with self.assertRaises(BusinessError):
            self.sales.approve_sales_order(self.actor, "DIST-SALES", "SO-S1")
        first = self.sales.fulfill_sales_order(
            self.actor, "DIST-SALES", "SO-S1", "WH-S", "sales-idem-1"
        )
        again = self.sales.fulfill_sales_order(
            self.actor, "DIST-SALES", "SO-S1", "WH-S", "sales-idem-1"
        )
        self.assertEqual(first, again)
        order = self.sales.sales_order(self.actor, "DIST-SALES", "SO-S1")
        self.assertEqual(order["status"], "fulfilled")
        self.assertEqual(order["lines"][0]["fulfilled_quantity"], 7)
        self.assertEqual(
            [(r["batch_id"], r["quantity"]) for r in order["fulfillments"]],
            [("BATCH-S1", 4), ("BATCH-S2", 3)],
        )

    def test_fulfilment_idempotency_key_cannot_be_reused_for_another_order(self):
        self._approved_order("SO-IDEM-A", 1)
        self.sales.fulfill_sales_order(
            self.actor, "DIST-SALES", "SO-IDEM-A", "WH-S", "same-key-1"
        )
        self.sales.register_customer(self.actor, "DIST-SALES", "CUST-IDEM-B", "Second Pharmacy")
        self.sales.create_sales_order(
            self.actor, "DIST-SALES", "SO-IDEM-B", "CUST-IDEM-B",
            [{"product_id": "PROD-S", "quantity": 1, "unit_price_minor": 320}],
        )
        self.sales.approve_sales_order(
            claims(Role.DISTRIBUTOR, "DIST-SALES", "second-approver"),
            "DIST-SALES", "SO-IDEM-B",
        )
        with self.assertRaises(BusinessError):
            self.sales.fulfill_sales_order(
                self.actor, "DIST-SALES", "SO-IDEM-B", "WH-S", "same-key-1"
            )

    def test_duplicate_product_lines_share_one_fefo_stock_pool(self):
        self.sales.register_customer(self.actor, "DIST-SALES", "CUST-SPLIT", "Split Order Pharmacy")
        self.sales.create_sales_order(
            self.actor, "DIST-SALES", "SO-SPLIT", "CUST-SPLIT",
            [
                {"product_id": "PROD-S", "quantity": 3, "unit_price_minor": 300},
                {"product_id": "PROD-S", "quantity": 3, "unit_price_minor": 310},
            ],
        )
        approver = claims(Role.DISTRIBUTOR, "DIST-SALES", "split-approver")
        self.sales.approve_sales_order(approver, "DIST-SALES", "SO-SPLIT")
        self.sales.fulfill_sales_order(
            self.actor, "DIST-SALES", "SO-SPLIT", "WH-S", "sales-split-idem"
        )
        order = self.sales.sales_order(self.actor, "DIST-SALES", "SO-SPLIT")
        self.assertEqual(sum(line["fulfilled_quantity"] for line in order["lines"]), 6)
        self.assertEqual(
            sum(line["quantity"] for line in order["fulfillments"] if line["batch_id"] == "BATCH-S1"),
            4,
        )

    def test_insufficient_stock_rolls_back_all_dispatches(self):
        self._approved_order("SO-S2", 20)
        before = self.trace.conn.execute("SELECT COUNT(*) FROM inventory_movements").fetchone()[0]
        with self.assertRaises(BusinessError):
            self.sales.fulfill_sales_order(
                self.actor, "DIST-SALES", "SO-S2", "WH-S", "sales-insufficient"
            )
        after = self.trace.conn.execute("SELECT COUNT(*) FROM inventory_movements").fetchone()[0]
        self.assertEqual(before, after)
        self.assertEqual(self.sales.sales_order(self.actor, "DIST-SALES", "SO-S2")["status"], "approved")

    def test_return_intake_is_capped_and_stays_out_of_saleable_stock(self):
        from pharmatrace.core.quality import QualityCore

        self._approved_order("SO-RET", 4)
        self.sales.fulfill_sales_order(
            self.actor, "DIST-SALES", "SO-RET", "WH-S", "return-origin-1"
        )
        line_id = self.sales.sales_order(self.actor, "DIST-SALES", "SO-RET")["lines"][0]["id"]
        quality = QualityCore(self.trace.conn, self.trace.ledger, self.inventory)
        quality.register_customer_return(
            self.actor, "DIST-SALES", "RET-1", "SO-RET", line_id, "BATCH-S1", 2,
            "Temperature excursion reported by customer",
        )
        with self.assertRaises(BusinessError):
            quality.register_customer_return(
                self.actor, "DIST-SALES", "RET-2", "SO-RET", line_id, "BATCH-S1", 3,
                "Duplicate quantity claim",
            )
        quality.review_customer_return(
            claims(Role.DISTRIBUTOR, "DIST-SALES", "qa-reviewer"), "DIST-SALES", "RET-1", "quarantined"
        )
        record = quality.return_record(self.actor, "DIST-SALES", "RET-1")
        self.assertEqual(record["status"], "quarantined")
        balance = self.trace.conn.execute(
            "SELECT on_hand FROM inventory_balances WHERE org_id='DIST-SALES' AND warehouse_id='WH-S' AND batch_id='BATCH-S1'"
        ).fetchone()[0]
        self.assertEqual(balance, 0)

    def test_recall_report_identifies_downstream_customers_and_holds_batch(self):
        from pharmatrace.core.quality import QualityCore

        self._approved_order("SO-REC", 4)
        self.sales.fulfill_sales_order(
            self.actor, "DIST-SALES", "SO-REC", "WH-S", "recall-origin-1"
        )
        quality = QualityCore(self.trace.conn, self.trace.ledger, self.inventory)
        quality.create_recall(
            self.quality, "DIST-SALES", "REC-1", ["BATCH-S1"],
            "Suspected quality defect", "critical",
        )
        report = quality.recall_report(self.actor, "DIST-SALES", "REC-1")
        self.assertEqual(report["status"], "open")
        self.assertEqual(report["batches"], ["BATCH-S1"])
        self.assertEqual(len(report["affected_shipments"]), 1)
        self.assertEqual(report["affected_shipments"][0]["customer_id"], "CUST-S1")
        self.assertEqual(report["affected_shipments"][0]["quantity_shipped"], 4)
        status = self.trace.conn.execute(
            "SELECT status FROM batches WHERE id='BATCH-S1'"
        ).fetchone()[0]
        self.assertEqual(status, "recalled")

    def test_recall_is_atomic_for_unknown_batch(self):
        from pharmatrace.core.quality import QualityCore

        quality = QualityCore(self.trace.conn, self.trace.ledger, self.inventory)
        with self.assertRaises(BusinessError):
            quality.create_recall(
                self.quality, "DIST-SALES", "REC-BAD", ["BATCH-S1", "UNKNOWN"],
                "Batch mismatch", "high",
            )
        self.assertIsNone(self.trace.conn.execute(
            "SELECT id FROM recall_cases WHERE id='REC-BAD'"
        ).fetchone())

    def test_cross_tenant_sales_access_is_denied(self):
        other = claims(Role.DISTRIBUTOR, "OTHER-ORG", "other-user")
        with self.assertRaises(AuthError):
            self.sales.register_customer(other, "DIST-SALES", "CUST-OTHER", "Other Pharmacy")


    def test_command_center_reports_orders_customers_and_fulfilled_revenue(self):
        self._approved_order("SO-COMMERCIAL", 3)
        before = self.sales.command_center(self.actor, "DIST-SALES")
        self.assertEqual(before["customer_count"], 1)
        self.assertEqual(before["active_customer_count"], 1)
        self.assertEqual(before["orders_by_status"], {"approved": 1})
        self.assertEqual(before["sales_by_currency"][0]["fulfilled_revenue_minor"], 0)
        self.sales.fulfill_sales_order(
            self.actor, "DIST-SALES", "SO-COMMERCIAL", "WH-S", "commercial-fulfil-1"
        )
        after = self.sales.command_center(self.actor, "DIST-SALES")
        self.assertEqual(after["orders_by_status"], {"fulfilled": 1})
        self.assertEqual(after["sales_by_currency"][0]["fulfilled_revenue_minor"], 960)
        self.assertEqual(after["recent_orders"][0]["fulfilled_units"], 3)
        self.assertIn("not invoices paid", after["revenue_definition"])

    def test_customer_directory_and_active_product_catalog_are_scoped(self):
        self.sales.register_customer(self.actor, "DIST-SALES", "CUST-DIR", "Directory Pharmacy")
        snapshot = self.sales.command_center(self.actor, "DIST-SALES")
        self.assertEqual(snapshot["customers"][0]["customer_id"], "CUST-DIR")
        self.assertEqual(snapshot["customers"][0]["legal_name"], "Directory Pharmacy")
        products = self.sales.active_product_catalog(self.actor, "DIST-SALES")
        self.assertEqual(len(products), 1)
        self.assertEqual(products[0]["product_id"], "PROD-S")
        self.assertEqual(products[0]["gtin"], "05012345678900")
        with self.assertRaises(AuthError):
            self.sales.active_product_catalog(self.quality, "DIST-SALES")
        with self.assertRaises(AuthError):
            self.sales.active_product_catalog(self.actor, "OTHER-ORG")

    def test_command_center_is_tenant_scoped_and_permission_guarded(self):
        from pharmatrace.core.security import AuthError
        with self.assertRaises(AuthError):
            self.sales.command_center(self.actor, "OTHER-ORG")
        with self.assertRaises(AuthError):
            self.sales.command_center(self.quality, "DIST-SALES")


if __name__ == "__main__":
    unittest.main()
