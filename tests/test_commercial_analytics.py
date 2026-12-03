import unittest
from datetime import date, timedelta

from pharmatrace.core.business import BusinessCore, BusinessError
from pharmatrace.core.finance import FinanceCore
from pharmatrace.core.sales import SalesCore
from pharmatrace.core.security import AuthError, Role
from pharmatrace.core.service import TraceService
from tests.helpers import claims


class TestCommercialAnalytics(unittest.TestCase):
    def setUp(self):
        self.trace = TraceService()
        self.inventory = BusinessCore(self.trace.conn, self.trace.ledger)
        self.sales = SalesCore(self.trace.conn, self.trace.ledger, self.inventory)
        self.finance = FinanceCore(self.trace.conn, self.trace.ledger, self.inventory)
        self.inventory.provision_organization("DIST-AN", "Analytics Distributor", "distributor")
        self.actor = claims(Role.DISTRIBUTOR, "DIST-AN", "buyer-operator")
        self.approver = claims(Role.DISTRIBUTOR, "DIST-AN", "buyer-approver")
        self.quality = claims(Role.REGULATOR, "DIST-AN", "quality-officer")
        self.inventory.create_site(self.actor, "DIST-AN", "SITE-AN", "MAIN", "Main site", "warehouse")
        self.inventory.create_warehouse(self.actor, "DIST-AN", "WH-AN", "SITE-AN", "CENTRAL", "Central")
        self.inventory.register_product(
            self.actor, "DIST-AN", "PROD-AN", "05012345678900", "Amoxicillin 500 mg"
        )
        self.inventory.register_supplier(self.actor, "DIST-AN", "SUP-AN", "Qualified supplier")
        self.inventory.qualify_supplier(self.quality, "DIST-AN", "SUP-AN", "approved")
        expiry = (date.today() + timedelta(days=180)).isoformat()
        self.inventory.create_purchase_order(
            self.actor, "DIST-AN", "PO-AN-1", "SUP-AN",
            [{"product_id": "PROD-AN", "quantity": 5, "unit_price_minor": 100}],
            "EUR",
        )
        self.inventory.approve_purchase_order(self.approver, "DIST-AN", "PO-AN-1")
        line1 = self.inventory.purchase_order(self.actor, "DIST-AN", "PO-AN-1")["lines"][0]["id"]
        receipt_one = self.inventory.receive_purchase_order_line(
            self.actor, "DIST-AN", "PO-AN-1", line1, "WH-AN",
            "BATCH-AN", "LOT-AN", expiry, 5, "receipt-cost-1",
        )
        self.inventory.create_purchase_order(
            self.actor, "DIST-AN", "PO-AN-2", "SUP-AN",
            [{"product_id": "PROD-AN", "quantity": 5, "unit_price_minor": 150}],
            "EUR",
        )
        self.inventory.approve_purchase_order(self.approver, "DIST-AN", "PO-AN-2")
        line2 = self.inventory.purchase_order(self.actor, "DIST-AN", "PO-AN-2")["lines"][0]["id"]
        self.inventory.receive_purchase_order_line(
            self.actor, "DIST-AN", "PO-AN-2", line2, "WH-AN",
            "BATCH-AN", "LOT-AN", expiry, 5, "receipt-cost-2",
        )
        self.landed_cost_id = self.finance.record_landed_cost(
            self.actor, "DIST-AN", receipt_one, "freight", 52, "EUR",
            "FREIGHT-INV-001", "Inbound refrigerated transport",
            "landed-cost-001",
        )
        self.inventory.set_batch_status(self.quality, "DIST-AN", "BATCH-AN", "released")
        self.inventory.receive_stock(
            self.actor, "DIST-AN", "WH-AN", "BATCH-AN", 10, "quality-released receipt", "stock-cost-1"
        )
        self.sales.register_customer(self.actor, "DIST-AN", "CUST-AN", "Regional Pharmacy")
        self.sales.create_sales_order(
            self.actor, "DIST-AN", "SO-AN", "CUST-AN",
            [{"product_id": "PROD-AN", "quantity": 6, "unit_price_minor": 250}],
            "EUR",
        )
        self.sales.approve_sales_order(self.approver, "DIST-AN", "SO-AN")
        self.sales.fulfill_sales_order(self.actor, "DIST-AN", "SO-AN", "WH-AN", "fulfil-cost-1")

    def test_batch_cost_is_allocated_to_fulfilment_and_profit(self):
        report = self.finance.profitability_report(self.actor, "DIST-AN")
        product = report["by_product"][0]
        self.assertEqual(product["quantity"], 6)
        self.assertEqual(product["revenue_minor"], 1500)
        self.assertEqual(product["gross_profit_minor"], 798)
        self.assertEqual(product["gross_margin_bps"], 5320)
        self.assertTrue(product["margin_comparable"])
        allocations = self.trace.conn.execute(
            """SELECT quantity,unit_cost_minor FROM sales_fulfillment_cost_allocations
               WHERE org_id='DIST-AN' ORDER BY unit_cost_minor"""
        ).fetchall()
        self.assertEqual(allocations, [(5, 100), (1, 150)])
        allocated_values = self.trace.conn.execute(
            """SELECT a.quantity,v.cost_total_minor
               FROM sales_fulfillment_cost_allocations a
               JOIN sales_fulfillment_cost_amounts v ON v.allocation_id=a.id
               WHERE a.org_id='DIST-AN' ORDER BY a.quantity DESC"""
        ).fetchall()
        self.assertEqual(allocated_values, [(5, 552), (1, 150)])

    def test_landed_cost_is_idempotent_and_currency_locked(self):
        duplicate = self.finance.record_landed_cost(
            self.actor, "DIST-AN",
            self.trace.conn.execute(
                "SELECT id FROM goods_receipts WHERE idempotency_key='receipt-cost-1'"
            ).fetchone()[0],
            "freight", 52, "EUR", "FREIGHT-INV-001",
            "Inbound refrigerated transport", "landed-cost-001",
        )
        self.assertEqual(duplicate, self.landed_cost_id)
        with self.assertRaises(BusinessError):
            self.finance.record_landed_cost(
                self.actor, "DIST-AN",
                self.trace.conn.execute(
                    "SELECT id FROM goods_receipts WHERE idempotency_key='receipt-cost-2'"
                ).fetchone()[0],
                "customs", 25, "USD", "CUSTOMS-001",
                "Import customs charge", "landed-cost-wrong-currency",
            )

    def test_receipt_landed_cost_statement_is_auditable(self):
        receipt = self.trace.conn.execute(
            "SELECT id FROM goods_receipts WHERE idempotency_key='receipt-cost-1'"
        ).fetchone()[0]
        report = self.finance.landed_costs_for_receipt(self.actor, "DIST-AN", receipt)
        self.assertEqual(report["landed_cost_total_minor"], 52)
        self.assertEqual(report["landed_unit_cost_minor_rounded"], 110)
        self.assertEqual(report["unallocated_rounding_remainder_minor"], 2)
        self.assertEqual(report["adjustments"][0]["reference"], "FREIGHT-INV-001")

    def test_landed_cost_cannot_revalue_a_partially_consumed_layer(self):
        receipt = self.trace.conn.execute(
            "SELECT id FROM goods_receipts WHERE idempotency_key='receipt-cost-2'"
        ).fetchone()[0]
        with self.assertRaises(BusinessError):
            self.finance.record_landed_cost(
                self.actor, "DIST-AN", receipt, "insurance", 20, "EUR",
                "INS-POST-SHIP", "Late cost after dispatch", "landed-cost-late",
            )

    def test_currency_mismatch_never_reports_fabricated_gross_margin(self):
        self.sales.create_sales_order(
            self.actor, "DIST-AN", "SO-AN-FX", "CUST-AN",
            [{"product_id": "PROD-AN", "quantity": 1, "unit_price_minor": 400}],
            "USD",
        )
        self.sales.approve_sales_order(self.approver, "DIST-AN", "SO-AN-FX")
        self.sales.fulfill_sales_order(
            self.actor, "DIST-AN", "SO-AN-FX", "WH-AN", "fulfil-cost-fx",
        )
        report = self.finance.profitability_report(self.actor, "DIST-AN")
        fx_row = next(row for row in report["details"] if row["sales_currency"] == "USD")
        self.assertEqual(fx_row["cost_currency"], "EUR")
        self.assertFalse(fx_row["margin_comparable"])
        self.assertIsNone(fx_row["gross_profit_minor"])
        self.assertEqual(fx_row["uncosted_or_fx_quantity"], 1)

    def test_inventory_capital_uses_remaining_cost_layer_quantity(self):
        report = self.finance.inventory_capital_report(self.actor, "DIST-AN")
        product = report["products"][0]
        self.assertEqual(product["on_hand_quantity"], 4)
        self.assertEqual(product["cost_layers_by_currency"][0]["costed_quantity"], 4)
        self.assertEqual(product["cost_layers_by_currency"][0]["inventory_cost_minor"], 600)
        self.assertEqual(product["uncosted_or_reconciliation_quantity"], 0)
        self.assertTrue(product["valuation_complete"])

    def test_replenishment_uses_fulfilled_units_not_ordered_units(self):
        report = self.finance.replenishment_report(
            self.actor, "DIST-AN", window_days=90,
            lead_time_days=30, safety_stock_days=14,
        )
        product = report["products"][0]
        self.assertEqual(product["shipped_quantity"], 6)
        self.assertEqual(product["available_stock"], 4)
        self.assertEqual(product["reorder_point_quantity"], 3)
        self.assertEqual(product["suggested_reorder_quantity"], 0)

    def test_replenishment_offsets_shortage_with_qualified_inbound_due_within_horizon(self):
        due_date = (date.today() + timedelta(days=14)).isoformat()
        self.inventory.create_purchase_order(
            self.actor, "DIST-AN", "PO-INBOUND", "SUP-AN",
            [{"product_id": "PROD-AN", "quantity": 10, "unit_price_minor": 125}],
            "EUR", due_date,
        )
        self.inventory.approve_purchase_order(
            self.approver, "DIST-AN", "PO-INBOUND"
        )
        report = self.finance.replenishment_report(
            self.actor, "DIST-AN", window_days=90,
            lead_time_days=90, safety_stock_days=14,
        )
        product = report["products"][0]
        self.assertEqual(product["available_stock"], 4)
        self.assertEqual(product["confirmed_incoming_within_lead_time"], 10)
        self.assertEqual(product["projected_available_stock"], 14)
        self.assertEqual(product["reorder_point_quantity"], 7)
        self.assertEqual(product["suggested_reorder_quantity"], 0)
        self.assertFalse(product["reorder_recommended"])
        self.assertEqual(product["signal"], "covered")

    def test_replenishment_does_not_count_overdue_or_undated_purchase_orders(self):
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        self.inventory.create_purchase_order(
            self.actor, "DIST-AN", "PO-OVERDUE-RISK", "SUP-AN",
            [{"product_id": "PROD-AN", "quantity": 20, "unit_price_minor": 125}],
            "EUR", yesterday,
        )
        self.inventory.approve_purchase_order(
            self.approver, "DIST-AN", "PO-OVERDUE-RISK"
        )
        self.inventory.create_purchase_order(
            self.actor, "DIST-AN", "PO-UNDATED-RISK", "SUP-AN",
            [{"product_id": "PROD-AN", "quantity": 30, "unit_price_minor": 125}],
            "EUR",
        )
        self.inventory.approve_purchase_order(
            self.approver, "DIST-AN", "PO-UNDATED-RISK"
        )
        report = self.finance.replenishment_report(
            self.actor, "DIST-AN", window_days=90,
            lead_time_days=30, safety_stock_days=14,
        )
        product = report["products"][0]
        self.assertEqual(product["confirmed_incoming_within_lead_time"], 0)
        self.assertEqual(product["overdue_open_purchase_order_units"], 20)
        self.assertEqual(product["undated_open_purchase_order_units"], 30)
        self.assertEqual(product["projected_available_stock"], 4)
        self.assertIn("overdue_purchase_order_not_counted", product["inventory_alerts"])
        self.assertIn("undated_purchase_order_not_counted", product["inventory_alerts"])

    def test_replenishment_excludes_recalled_stock_from_saleable_availability(self):
        self.inventory.set_batch_status(
            self.quality, "DIST-AN", "BATCH-AN", "recalled"
        )
        report = self.finance.replenishment_report(
            self.actor, "DIST-AN", window_days=90,
            lead_time_days=30, safety_stock_days=14,
        )
        product = report["products"][0]
        self.assertEqual(product["physical_on_hand_stock"], 4)
        self.assertEqual(product["saleable_on_hand_stock"], 0)
        self.assertEqual(product["recalled_or_blocked_stock"], 4)
        self.assertEqual(product["excluded_from_saleable_stock"], 4)
        self.assertEqual(product["available_stock"], 0)
        self.assertIn("recalled_or_blocked_stock_excluded", product["inventory_alerts"])
        self.assertIn("saleable_stock_shortage", product["inventory_alerts"])
        self.assertEqual(product["signal"], "reorder")

    def test_cross_tenant_analytics_are_denied(self):
        outsider = claims(Role.DISTRIBUTOR, "OTHER-AN", "outsider")
        with self.assertRaises(AuthError):
            self.finance.profitability_report(outsider, "DIST-AN")


    def test_procurement_stock_risk_requires_procurement_read_permission(self):
        with self.assertRaises(AuthError):
            self.finance.replenishment_report(
                self.quality, "DIST-AN", permission="procurement:read"
            )

    def test_supplier_intelligence_uses_recorded_procurement_evidence(self):
        report = self.inventory.supplier_intelligence(self.actor, "DIST-AN")
        self.assertEqual(report["totals"]["supplier_count"], 1)
        supplier = report["suppliers"][0]
        self.assertEqual(supplier["supplier_id"], "SUP-AN")
        self.assertEqual(supplier["purchase_order_count"], 2)
        self.assertEqual(supplier["ordered_units"], 10)
        self.assertEqual(supplier["received_units"], 10)
        self.assertEqual(supplier["unit_receipt_completion_percent"], 100.0)
        self.assertFalse(supplier["evidence_coverage"]["delivery_timeliness"])
        self.assertTrue(supplier["evidence_coverage"]["supplier_quality_rejection_rate"].startswith("not_available"))
        self.assertEqual(
            supplier["receipt_batch_status_snapshot"]["released"]["received_quantity"], 10
        )
        self.assertEqual(report["scope"], "organization")

    def test_supplier_delivery_metrics_use_expected_date_and_receipt_timestamps(self):
        due_date = (date.today() - timedelta(days=2)).isoformat()
        expiry = (date.today() + timedelta(days=180)).isoformat()
        self.inventory.create_purchase_order(
            self.actor, "DIST-AN", "PO-OVERDUE", "SUP-AN",
            [{"product_id": "PROD-AN", "quantity": 5, "unit_price_minor": 125}],
            "EUR", due_date,
        )
        self.inventory.approve_purchase_order(self.approver, "DIST-AN", "PO-OVERDUE")
        self.assertEqual(
            self.inventory.purchase_order(self.actor, "DIST-AN", "PO-OVERDUE")["expected_delivery_date"],
            due_date,
        )
        line_id = self.inventory.purchase_order(
            self.actor, "DIST-AN", "PO-OVERDUE"
        )["lines"][0]["id"]
        self.inventory.receive_purchase_order_line(
            self.actor, "DIST-AN", "PO-OVERDUE", line_id, "WH-AN",
            "BATCH-OVERDUE", "LOT-OVERDUE", expiry, 2, "receipt-overdue",
        )
        report = self.inventory.supplier_intelligence(self.actor, "DIST-AN")
        supplier = report["suppliers"][0]
        delivery = supplier["delivery_performance"]
        self.assertTrue(supplier["evidence_coverage"]["delivery_timeliness"])
        self.assertEqual(delivery["due_order_count"], 1)
        self.assertEqual(delivery["due_order_units"], 5)
        self.assertEqual(delivery["on_time_received_units"], 0)
        self.assertEqual(delivery["on_time_delivery_percent"], 0.0)
        self.assertEqual(delivery["overdue_open_order_count"], 1)
        self.assertEqual(delivery["overdue_open_units"], 3)

    def test_purchase_order_expected_delivery_date_must_be_iso_date(self):
        with self.assertRaises(BusinessError):
            self.inventory.create_purchase_order(
                self.actor, "DIST-AN", "PO-BAD-DATE", "SUP-AN",
                [{"product_id": "PROD-AN", "quantity": 1, "unit_price_minor": 10}],
                "EUR", "03-12-2026",
            )

    def test_supplier_price_benchmarks_match_product_and_currency_only(self):
        self.inventory.register_supplier(
            self.actor, "DIST-AN", "SUP-PEER", "Peer supplier"
        )
        self.inventory.qualify_supplier(
            self.quality, "DIST-AN", "SUP-PEER", "approved"
        )
        self.inventory.create_purchase_order(
            self.actor, "DIST-AN", "PO-PEER-EUR", "SUP-PEER",
            [{"product_id": "PROD-AN", "quantity": 10, "unit_price_minor": 200}],
            "EUR",
        )
        self.inventory.approve_purchase_order(
            self.approver, "DIST-AN", "PO-PEER-EUR"
        )
        self.inventory.create_purchase_order(
            self.actor, "DIST-AN", "PO-PEER-USD", "SUP-PEER",
            [{"product_id": "PROD-AN", "quantity": 10, "unit_price_minor": 300}],
            "USD",
        )
        self.inventory.approve_purchase_order(
            self.approver, "DIST-AN", "PO-PEER-USD"
        )
        report = self.inventory.supplier_intelligence(self.actor, "DIST-AN")
        own = next(item for item in report["suppliers"] if item["supplier_id"] == "SUP-AN")
        comparison = own["same_product_currency_price_comparisons"]
        self.assertEqual(len(comparison), 1)
        self.assertEqual(comparison[0]["currency"], "EUR")
        self.assertEqual(comparison[0]["supplier_weighted_unit_price_minor"], 125.0)
        self.assertEqual(comparison[0]["peer_weighted_unit_price_minor"], 200.0)
        self.assertEqual(comparison[0]["delta_vs_peers_percent"], -37.5)

    def test_supplier_concentration_identifies_single_source_and_qualified_alternatives(self):
        report = self.inventory.supplier_concentration_risk(self.actor, "DIST-AN")
        product = report["products"][0]
        self.assertEqual(product["product_id"], "PROD-AN")
        self.assertEqual(product["risk_level"], "single_source")
        self.assertEqual(product["qualified_supplier_count_with_recent_order_history"], 1)
        self.assertEqual(product["leading_supplier_share_percent"], 100.0)
        self.assertEqual(product["alternative_suppliers_with_recent_order_history"], [])

        self.inventory.register_supplier(self.actor, "DIST-AN", "SUP-ALT", "Qualified alternative")
        self.inventory.qualify_supplier(self.quality, "DIST-AN", "SUP-ALT", "approved")
        self.inventory.create_purchase_order(
            self.actor, "DIST-AN", "PO-ALT", "SUP-ALT",
            [{"product_id": "PROD-AN", "quantity": 10, "unit_price_minor": 140}], "EUR",
        )
        self.inventory.approve_purchase_order(self.approver, "DIST-AN", "PO-ALT")
        report = self.inventory.supplier_concentration_risk(self.actor, "DIST-AN")
        product = report["products"][0]
        self.assertEqual(product["risk_level"], "diversified")
        self.assertEqual(product["qualified_supplier_count_with_recent_order_history"], 2)
        self.assertEqual(product["leading_supplier_share_percent"], 50.0)
        self.assertEqual(len(product["alternative_suppliers_with_recent_order_history"]), 1)

    def test_supplier_concentration_is_tenant_scoped_and_requires_procurement_permission(self):
        outsider = claims(Role.DISTRIBUTOR, "OTHER-AN", "outsider")
        with self.assertRaises(AuthError):
            self.inventory.supplier_concentration_risk(outsider, "DIST-AN")
        with self.assertRaises(AuthError):
            self.inventory.supplier_concentration_risk(self.quality, "DIST-AN")
        with self.assertRaises(BusinessError):
            self.inventory.supplier_concentration_risk(self.actor, "DIST-AN", window_days=10)

    def test_procurement_decision_engine_explains_reorder_and_qualified_price_candidate(self):
        self.trace.conn.execute(
            "UPDATE inventory_balances SET on_hand=0,reserved=0 WHERE org_id='DIST-AN'"
        )
        report = self.finance.procurement_decision_engine(
            self.actor, "DIST-AN", window_days=90, lead_time_days=30, safety_stock_days=14,
        )
        self.assertEqual(report["decision_count"], 1)
        decision = report["decisions"][0]
        self.assertEqual(decision["product_id"], "PROD-AN")
        self.assertGreater(decision["recommended_order_quantity"], 0)
        self.assertEqual(decision["candidate_supplier"]["supplier_id"], "SUP-AN")
        self.assertEqual(decision["candidate_supplier"]["currency"], "EUR")
        self.assertEqual(decision["currency_comparison_status"], "lowest_observed_price_candidate")
        self.assertIn("candidate_is_not_a_purchase_order_or_capacity_confirmation", decision["warnings"])

    def test_procurement_decision_engine_blocks_cross_currency_ranking(self):
        self.trace.conn.execute(
            "UPDATE inventory_balances SET on_hand=0,reserved=0 WHERE org_id='DIST-AN'"
        )
        self.inventory.create_purchase_order(
            self.actor, "DIST-AN", "PO-AN-USD", "SUP-AN",
            [{"product_id": "PROD-AN", "quantity": 4, "unit_price_minor": 1}],
            "USD",
        )
        self.inventory.approve_purchase_order(self.approver, "DIST-AN", "PO-AN-USD")
        report = self.finance.procurement_decision_engine(self.actor, "DIST-AN")
        decision = report["decisions"][0]
        self.assertIsNone(decision["candidate_supplier"])
        self.assertEqual(decision["currency_comparison_status"], "multiple_currencies_not_comparable")
        self.assertIn("cross_currency_comparison_blocked", decision["warnings"])

    def test_procurement_decision_engine_is_tenant_scoped_and_permissioned(self):
        outsider = claims(Role.DISTRIBUTOR, "OTHER-AN", "outsider")
        with self.assertRaises(AuthError):
            self.finance.procurement_decision_engine(outsider, "DIST-AN")
        with self.assertRaises(AuthError):
            self.finance.procurement_decision_engine(self.quality, "DIST-AN")

    def test_rfq_quote_comparison_and_award_creates_draft_po(self):
        self.inventory.register_supplier(self.actor, "DIST-AN", "SUP-AN-2", "Second supplier")
        self.inventory.qualify_supplier(self.quality, "DIST-AN", "SUP-AN-2", "approved")
        closing = (date.today() + timedelta(days=10)).isoformat()
        validity = (date.today() + timedelta(days=20)).isoformat()
        self.inventory.create_rfq(
            self.actor, "DIST-AN", "RFQ-AN-1", "PROD-AN", 8, "EUR",
            closing, ["SUP-AN", "SUP-AN-2"],
        )
        quote_id = self.inventory.submit_rfq_quote(
            self.actor, "DIST-AN", "RFQ-AN-1", "SUP-AN", 120, "EUR",
            1, 14, validity, "Temperature-controlled delivery",
        )
        detail = self.inventory.rfq_detail(self.actor, "DIST-AN", "RFQ-AN-1")
        self.assertEqual(detail["comparable_quote_count"], 1)
        self.assertTrue(detail["quotes"][0]["meets_requested_quantity"])
        order_id = self.inventory.award_rfq_quote(
            self.actor, "DIST-AN", "RFQ-AN-1", quote_id, "PO-RFQ-AN-1",
        )
        order = self.inventory.purchase_order(self.actor, "DIST-AN", order_id)
        self.assertEqual(order["status"], "draft")
        self.assertEqual(order["lines"][0]["ordered_quantity"], 8)
        self.assertEqual(order["lines"][0]["unit_price_minor"], 120)
        self.assertEqual(order["expected_delivery_date"], (date.today() + timedelta(days=14)).isoformat())
        self.assertEqual(self.inventory.rfq_detail(self.actor, "DIST-AN", "RFQ-AN-1")["status"], "awarded")
        with self.assertRaises(BusinessError):
            self.inventory.approve_purchase_order(self.actor, "DIST-AN", order_id)
        self.inventory.approve_purchase_order(self.approver, "DIST-AN", order_id)
        self.assertEqual(self.inventory.purchase_order(self.actor, "DIST-AN", order_id)["status"], "approved")

    def test_rfq_rejects_uninvited_supplier_currency_mismatch_and_cross_tenant(self):
        closing = (date.today() + timedelta(days=10)).isoformat()
        validity = (date.today() + timedelta(days=20)).isoformat()
        self.inventory.create_rfq(
            self.actor, "DIST-AN", "RFQ-AN-2", "PROD-AN", 4, "EUR",
            closing, ["SUP-AN"],
        )
        with self.assertRaises(BusinessError):
            self.inventory.submit_rfq_quote(
                self.actor, "DIST-AN", "RFQ-AN-2", "SUP-AN", 100, "USD", 1, 7, validity,
            )
        self.inventory.register_supplier(self.actor, "DIST-AN", "SUP-AN-3", "Uninvited supplier")
        self.inventory.qualify_supplier(self.quality, "DIST-AN", "SUP-AN-3", "approved")
        with self.assertRaises(BusinessError):
            self.inventory.submit_rfq_quote(
                self.actor, "DIST-AN", "RFQ-AN-2", "SUP-AN-3", 100, "EUR", 1, 7, validity,
            )
        outsider = claims(Role.DISTRIBUTOR, "OTHER-AN", "outsider")
        with self.assertRaises(AuthError):
            self.inventory.rfq_detail(outsider, "DIST-AN", "RFQ-AN-2")

    def test_rfq_award_rejects_expired_or_ineligible_minimum_quantity_quote(self):
        closing = (date.today() + timedelta(days=10)).isoformat()
        validity = (date.today() + timedelta(days=20)).isoformat()
        self.inventory.create_rfq(
            self.actor, "DIST-AN", "RFQ-AN-3", "PROD-AN", 3, "EUR",
            closing, ["SUP-AN"],
        )
        quote_id = self.inventory.submit_rfq_quote(
            self.actor, "DIST-AN", "RFQ-AN-3", "SUP-AN", 90, "EUR",
            5, 10, validity,
        )
        with self.assertRaises(BusinessError):
            self.inventory.award_rfq_quote(
                self.actor, "DIST-AN", "RFQ-AN-3", quote_id, "PO-RFQ-AN-3",
            )

    def test_supplier_intelligence_is_tenant_scoped_and_read_permissioned(self):
        outsider = claims(Role.DISTRIBUTOR, "OTHER-AN", "outsider")
        with self.assertRaises(AuthError):
            self.inventory.supplier_intelligence(outsider, "DIST-AN")
        with self.assertRaises(AuthError):
            self.inventory.supplier_intelligence(self.quality, "DIST-AN")


if __name__ == "__main__":
    unittest.main()
