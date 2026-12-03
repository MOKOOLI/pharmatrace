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

    def test_scoped_portal_exposes_only_invited_customer_batch_and_records_response(self):
        self.sales.register_customer(
            self.actor, "DIST-RECALL", "CUST-OTHER", "Other Pharmacy", "pharmacy"
        )
        self.sales.create_sales_order(
            self.actor, "DIST-RECALL", "SO-OTHER", "CUST-OTHER",
            [{"product_id": "PROD-R", "quantity": 2, "unit_price_minor": 250}],
        )
        self.sales.approve_sales_order(self.approver, "DIST-RECALL", "SO-OTHER")
        # Model a second downstream shipment that occurred before the recall hold.
        self.trace.conn.execute(
            "UPDATE batches SET status='released' WHERE id='BATCH-R' AND org_id='DIST-RECALL'"
        )
        self.sales.fulfill_sales_order(
            self.actor, "DIST-RECALL", "SO-OTHER", "WH-R", "fulfil-other"
        )
        self.trace.conn.execute(
            "UPDATE batches SET status='recalled' WHERE id='BATCH-R' AND org_id='DIST-RECALL'"
        )
        created = self.quality.create_recall_portal_link(
            self.actor, "DIST-RECALL", "REC-R", "CUST-R", "BATCH-R", 3600
        )
        token = created["token"]
        self.assertEqual(created["delivery_status"], "not_sent")
        self.assertEqual(created["portal_path"], "/portal/recalls#token=" + token)
        stored_hash = self.trace.conn.execute(
            "SELECT token_hash FROM recall_portal_links WHERE id=?",
            (created["portal_link_id"],),
        ).fetchone()[0]
        import hashlib
        self.assertNotEqual(stored_hash, token)
        self.assertEqual(stored_hash, hashlib.sha256(token.encode()).hexdigest())

        summary = self.quality.recall_portal_summary(token)
        self.assertEqual(summary["customer_name"], "Community Pharmacy")
        self.assertEqual(summary["lot"], "LOT-R")
        self.assertEqual(summary["quantity_shipped_in_recorded_fulfilments"], 4)
        self.assertNotIn("CUST-OTHER", str(summary))
        submitted = self.quality.submit_recall_portal_response(
            token, "acknowledged", idempotency_key="portal-ack-001"
        )
        self.assertTrue(submitted["recorded"])
        history = self.quality.recall_customer_response_history(
            self.actor, "DIST-RECALL", "REC-R"
        )
        self.assertEqual(history["events"][0]["recorded_by"],
                         "recall-portal:" + created["portal_link_id"])

    def test_portal_cannot_submit_internal_outreach_status(self):
        created = self.quality.create_recall_portal_link(
            self.actor, "DIST-RECALL", "REC-R", "CUST-R", "BATCH-R"
        )
        with self.assertRaises(BusinessError):
            self.quality.submit_recall_portal_response(
                created["token"], "unable_to_contact",
                idempotency_key="portal-invalid-outreach",
            )

    def test_portal_link_is_revocable_and_cannot_be_issued_for_unshipped_customer(self):
        with self.assertRaises(BusinessError):
            self.quality.create_recall_portal_link(
                self.actor, "DIST-RECALL", "REC-R", "UNKNOWN-CUSTOMER", "BATCH-R"
            )
        created = self.quality.create_recall_portal_link(
            self.actor, "DIST-RECALL", "REC-R", "CUST-R", "BATCH-R"
        )
        self.quality.revoke_recall_portal_link(
            self.actor, "DIST-RECALL", created["portal_link_id"]
        )
        with self.assertRaises(BusinessError):
            self.quality.recall_portal_summary(created["token"])
        with self.assertRaises(BusinessError):
            self.quality.submit_recall_portal_response(
                created["token"], "no_stock", idempotency_key="revoked-portal"
            )

    def test_reissuing_portal_link_revokes_previous_customer_batch_link(self):
        first = self.quality.create_recall_portal_link(
            self.actor, "DIST-RECALL", "REC-R", "CUST-R", "BATCH-R"
        )
        second = self.quality.create_recall_portal_link(
            self.actor, "DIST-RECALL", "REC-R", "CUST-R", "BATCH-R"
        )
        with self.assertRaises(BusinessError):
            self.quality.recall_portal_summary(first["token"])
        self.assertEqual(
            self.quality.recall_portal_summary(second["token"])["recall_id"], "REC-R"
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
