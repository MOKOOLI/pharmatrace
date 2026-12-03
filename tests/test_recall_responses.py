import unittest
from datetime import date, timedelta

from pharmatrace.core.business import BusinessCore, BusinessError
from pharmatrace.core.quality import QualityCore
from pharmatrace.core.sales import SalesCore
from pharmatrace.core.security import AuthError, Role
from pharmatrace.core.service import TraceService
from tests.helpers import claims


class TestRecallCustomerResponses(unittest.TestCase):
    def setUp(self):
        self.trace = TraceService()
        self.inventory = BusinessCore(self.trace.conn, self.trace.ledger)
        self.sales = SalesCore(self.trace.conn, self.trace.ledger, self.inventory)
        self.quality = QualityCore(self.trace.conn, self.trace.ledger, self.inventory)
        self.inventory.provision_organization("DIST-RECALL", "Recall Distributor", "distributor")
        self.actor = claims(Role.DISTRIBUTOR, "DIST-RECALL", "operator")
        self.approver = claims(Role.DISTRIBUTOR, "DIST-RECALL", "approver")
        self.regulator = claims(Role.REGULATOR, "DIST-RECALL", "regulator")
        self.pharmacy = claims(Role.PHARMACY, "DIST-RECALL", "pharmacy-user")
        self.inventory.create_site(
            self.actor, "DIST-RECALL", "SITE-R", "MAIN", "Main site", "warehouse"
        )
        self.inventory.create_warehouse(
            self.actor, "DIST-RECALL", "WH-R", "SITE-R", "CENTRAL", "Central warehouse"
        )
        self.inventory.register_product(
            self.actor, "DIST-RECALL", "PROD-R", "05012345678900", "Amoxicillin 500 mg"
        )
        expiry = (date.today() + timedelta(days=365)).isoformat()
        self.inventory.create_batch(
            self.actor, "DIST-RECALL", "BATCH-R", "PROD-R", "LOT-R", expiry
        )
        self.inventory.set_batch_status(self.regulator, "DIST-RECALL", "BATCH-R", "released")
        self.inventory.receive_stock(
            self.actor, "DIST-RECALL", "WH-R", "BATCH-R", 8, "PO-R", "receipt-r"
        )
        self.sales.register_customer(
            self.actor, "DIST-RECALL", "CUST-R", "Community Pharmacy", "pharmacy"
        )
        self.sales.create_sales_order(
            self.actor, "DIST-RECALL", "SO-R", "CUST-R",
            [{"product_id": "PROD-R", "quantity": 4, "unit_price_minor": 250}],
        )
        self.sales.approve_sales_order(self.approver, "DIST-RECALL", "SO-R")
        self.sales.fulfill_sales_order(
            self.actor, "DIST-RECALL", "SO-R", "WH-R", "fulfil-r"
        )
        self.quality.create_recall(
            self.regulator, "DIST-RECALL", "REC-R", ["BATCH-R"],
            "Suspected quality defect", "critical",
        )

    def _record(self, **overrides):
        payload = {
            "response_status": "acknowledged",
            "quantity_on_hand": 4,
            "quantity_quarantined": 3,
            "evidence_reference": "CUSTOMER-EMAIL-001",
            "idempotency_key": "response-r-1",
        }
        payload.update(overrides)
        return self.quality.record_customer_recall_response(
            self.actor, "DIST-RECALL", "REC-R", "CUST-R", "BATCH-R", **payload
        )

    def test_acknowledgement_is_idempotent_and_reported_with_coverage(self):
        first = self._record()
        again = self._record()
        self.assertEqual(first, again)
        report = self.quality.recall_report(self.actor, "DIST-RECALL", "REC-R")
        self.assertEqual(report["response_coverage"]["affected_customer_batches"], 1)
        self.assertEqual(report["response_coverage"]["response_recorded_customer_batches"], 1)
        self.assertEqual(report["response_coverage"]["coverage_percent"], 100.0)
        self.assertEqual(report["response_coverage"]["latest_status_counts"], {"acknowledged": 1})
        self.assertEqual(report["affected_shipments"][0]["customer_response"]["id"], first)

    def test_latest_response_is_current_state_and_history_is_append_only(self):
        first = self._record()
        second = self._record(
            response_status="quarantined",
            quantity_on_hand=4,
            quantity_quarantined=4,
            evidence_reference="CUSTOMER-QA-CASE-002",
            notes="Customer confirms all remaining units are segregated",
            idempotency_key="response-r-2",
        )
        self.assertNotEqual(first, second)
        report = self.quality.recall_report(self.actor, "DIST-RECALL", "REC-R")
        self.assertEqual(report["customer_responses"][0]["id"], second)
        self.assertEqual(report["customer_responses"][0]["response_status"], "quarantined")
        self.assertEqual(report["response_coverage"]["latest_status_counts"], {"quarantined": 1})
        history = self.quality.recall_customer_response_history(
            self.actor, "DIST-RECALL", "REC-R"
        )
        self.assertEqual(len(history["events"]), 2)
        self.assertEqual(history["events"][0]["id"], first)
        self.assertEqual(history["events"][1]["id"], second)

    def test_response_cannot_exceed_recorded_customer_batch_shipments(self):
        with self.assertRaises(BusinessError):
            self._record(quantity_on_hand=5, quantity_quarantined=4)
        with self.assertRaises(BusinessError):
            self.quality.record_customer_recall_response(
                self.actor, "DIST-RECALL", "REC-R", "UNKNOWN-CUSTOMER", "BATCH-R",
                "acknowledged", idempotency_key="unknown-customer",
            )
        with self.assertRaises(BusinessError):
            self.quality.record_customer_recall_response(
                self.actor, "DIST-RECALL", "REC-R", "CUST-R", "UNKNOWN-BATCH",
                "acknowledged", idempotency_key="unknown-batch",
            )

    def test_disposition_statuses_require_consistent_quantities_and_evidence(self):
        with self.assertRaises(BusinessError):
            self._record(
                response_status="quarantined",
                quantity_quarantined=0,
                idempotency_key="bad-quarantine",
            )
        with self.assertRaises(BusinessError):
            self._record(
                response_status="reported_destroyed",
                quantity_reported_destroyed=1,
                evidence_reference=None,
                idempotency_key="bad-destruction",
            )
        with self.assertRaises(BusinessError):
            self._record(
                response_status="no_stock",
                quantity_on_hand=1,
                evidence_reference="CUSTOMER-EMAIL-003",
                idempotency_key="bad-no-stock",
            )

    def test_pharmacy_cannot_write_supplier_side_recall_response(self):
        with self.assertRaises(AuthError):
            self.quality.record_customer_recall_response(
                self.pharmacy, "DIST-RECALL", "REC-R", "CUST-R", "BATCH-R",
                "acknowledged", idempotency_key="pharmacy-write",
            )

    def test_mixed_batch_statuses_are_preserved_during_recall_creation(self):
        expiry = (date.today() + timedelta(days=180)).isoformat()
        self.inventory.create_batch(
            self.actor, "DIST-RECALL", "BATCH-Q", "PROD-R", "LOT-Q", expiry, "quarantine"
        )
        self.quality.create_recall(
            self.regulator, "DIST-RECALL", "REC-MIXED", ["BATCH-R", "BATCH-Q"],
            "Multi-batch quality investigation", "high",
        )
        statuses = dict(self.trace.conn.execute(
            "SELECT id,status FROM batches WHERE org_id='DIST-RECALL'"
        ).fetchall())
        self.assertEqual(statuses["BATCH-R"], "recalled")
        self.assertEqual(statuses["BATCH-Q"], "quarantine")


if __name__ == "__main__":
    unittest.main()
