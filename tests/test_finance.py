import unittest
from datetime import date, timedelta

from pharmatrace.core.business import BusinessCore, BusinessError
from pharmatrace.core.finance import FinanceCore
from pharmatrace.core.sales import SalesCore
from pharmatrace.core.security import Role
from pharmatrace.core.service import TraceService
from tests.helpers import claims


class TestFinanceCore(unittest.TestCase):
    def setUp(self):
        self.trace = TraceService()
        self.inventory = BusinessCore(self.trace.conn, self.trace.ledger)
        self.sales = SalesCore(self.trace.conn, self.trace.ledger, self.inventory)
        self.finance = FinanceCore(self.trace.conn, self.trace.ledger, self.inventory)
        self.inventory.provision_organization("FIN-ORG", "Finance Test Distributor", "distributor")
        self.actor = claims(Role.DISTRIBUTOR, "FIN-ORG", "sales-user")
        self.approver = claims(Role.DISTRIBUTOR, "FIN-ORG", "sales-approver")
        self.inventory.create_site(self.actor, "FIN-ORG", "FIN-SITE", "MAIN", "Main", "warehouse")
        self.inventory.create_warehouse(self.actor, "FIN-ORG", "FIN-WH", "FIN-SITE", "WH", "Warehouse")
        self.inventory.register_product(
            self.actor, "FIN-ORG", "FIN-PROD", "05012345678900", "Amoxicillin 500 mg"
        )
        self.inventory.create_batch(
            self.actor, "FIN-ORG", "FIN-BATCH", "FIN-PROD",
            "FIN-LOT", (date.today() + timedelta(days=180)).isoformat(),
        )
        self.inventory.set_batch_status(
            claims(Role.REGULATOR, "FIN-ORG", "qa"), "FIN-ORG", "FIN-BATCH", "released"
        )
        self.inventory.receive_stock(
            self.actor, "FIN-ORG", "FIN-WH", "FIN-BATCH", 20, "FIN-RECEIPT", "fin-receipt-1"
        )
        self.sales.register_customer(self.actor, "FIN-ORG", "FIN-CUST", "Finance Pharmacy")
        self.sales.create_sales_order(
            self.actor, "FIN-ORG", "FIN-SO", "FIN-CUST",
            [{"product_id": "FIN-PROD", "quantity": 4, "unit_price_minor": 320}],
            "EUR",
        )

    def test_credit_limit_blocks_approval_and_reports_exposure(self):
        self.finance.set_credit_terms(
            self.actor, "FIN-ORG", "FIN-CUST", 1000, 30, "EUR"
        )
        position = self.finance.credit_position(self.actor, "FIN-ORG", "FIN-CUST")
        self.assertEqual(position["open_order_value_minor"], 1280)
        self.assertTrue(position["over_limit"])
        with self.assertRaises(BusinessError):
            self.sales.approve_sales_order(self.approver, "FIN-ORG", "FIN-SO")
        self.finance.set_credit_terms(
            self.actor, "FIN-ORG", "FIN-CUST", 2000, 30, "EUR"
        )
        self.sales.approve_sales_order(self.approver, "FIN-ORG", "FIN-SO")

    def test_invoice_partial_payment_full_payment_and_aging(self):
        self.finance.set_credit_terms(
            self.actor, "FIN-ORG", "FIN-CUST", 5000, 30, "EUR"
        )
        self.sales.approve_sales_order(self.approver, "FIN-ORG", "FIN-SO")
        self.sales.fulfill_sales_order(
            self.actor, "FIN-ORG", "FIN-SO", "FIN-WH", "fin-fulfil-1"
        )
        position_before_invoice = self.finance.credit_position(
            self.actor, "FIN-ORG", "FIN-CUST"
        )
        self.assertEqual(position_before_invoice["open_order_value_minor"], 1280)
        self.finance.issue_invoice(
            self.actor, "FIN-ORG", "FIN-INV", "INV-2026-001", "FIN-SO"
        )
        invoice = self.finance.invoice_record(self.actor, "FIN-ORG", "FIN-INV")
        self.assertEqual(invoice["subtotal_minor"], 1280)
        self.assertEqual(invoice["outstanding_minor"], 1280)
        overdue_date = (date.today() + timedelta(days=61)).isoformat()
        aging = self.finance.aging_report(self.actor, "FIN-ORG", overdue_date)
        self.assertEqual(aging["totals_by_currency"]["EUR"]["31_60"], 1280)

        payment_id = self.finance.record_payment(
            self.actor, "FIN-ORG", "FIN-PAY-1", "FIN-INV", 300,
            "BANK-REF-001", "finance-payment-1",
        )
        replay = self.finance.record_payment(
            self.actor, "FIN-ORG", "FIN-PAY-1", "FIN-INV", 300,
            "BANK-REF-001", "finance-payment-1",
        )
        self.assertEqual(payment_id, replay)
        with self.assertRaises(BusinessError):
            self.finance.record_payment(
                self.actor, "FIN-ORG", "FIN-PAY-X", "FIN-INV", 301,
                "BANK-REF-OTHER", "finance-payment-1",
            )
        partial = self.finance.invoice_record(self.actor, "FIN-ORG", "FIN-INV")
        self.assertEqual(partial["status"], "partially_paid")
        self.assertEqual(partial["outstanding_minor"], 980)

        self.finance.record_payment(
            self.actor, "FIN-ORG", "FIN-PAY-2", "FIN-INV", 980,
            "BANK-REF-002", "finance-payment-2",
        )
        paid = self.finance.invoice_record(self.actor, "FIN-ORG", "FIN-INV")
        self.assertEqual(paid["status"], "paid")
        self.assertEqual(paid["outstanding_minor"], 0)
        statement = self.finance.customer_statement(self.actor, "FIN-ORG", "FIN-CUST")
        self.assertEqual(statement["totals_by_currency"]["EUR"]["outstanding_minor"], 0)
        self.assertEqual(
            self.finance.aging_report(self.actor, "FIN-ORG", overdue_date)["invoices"], []
        )

    def test_invoice_requires_fully_fulfilled_order(self):
        with self.assertRaises(BusinessError):
            self.finance.issue_invoice(
                self.actor, "FIN-ORG", "FIN-INV-EARLY", "INV-EARLY", "FIN-SO"
            )


if __name__ == "__main__":
    unittest.main()
