"""Run with the paired inventory fixture in docs/inventory-care.md and a working CARE Redis."""

from decimal import Decimal
from unittest import skipUnless
from uuid import uuid4

from django.urls import reverse

from care_odoo_community.billing import flush_billing
from care_odoo_community.connector.connector import OdooConnector, OdooError
from care_odoo_community.models import BillingEvent
from care_odoo_community.settings import plugin_settings
from care_odoo_community.tests.test_inventory_live import LiveInventoryCase


@skipUnless(plugin_settings.CARE_ODOO_PAIRED, "Requires paired billing and inventory")
class LiveCashierTests(LiveInventoryCase):
    def test_split_payment_partial_returns_and_reconciled_cancellation(self):
        self.assertFalse(plugin_settings.CARE_ODOO_CASH_SESSIONS)
        response = self.client.post(reverse("medication-dispense-list"), self.dispense_data, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.check_balance(6, 1)
        invoice = self.issue_invoice(response.data["id"])
        self.assertEqual(invoice.total_gross, 8)  # Whole-unit rounding on the seeded Odoo company.
        self.assertEqual(flush_billing(), {"sent": 1, "pending": 0})

        cash_id = self.collect(invoice, 5, method="cash", returned_amount="2.00")
        cash = BillingEvent.objects.get(document_id=cash_id).payload
        self.assertEqual((cash["journal_input"], Decimal(cash["amount"])), ("cash", 3))
        self.assertEqual(flush_billing(), {"sent": 1, "pending": 0})

        # Odoo must reject 6 against the remaining 5, then settle the exact bank balance.
        bank_id = self.collect(invoice, 5)
        payment = BillingEvent.objects.get(document_id=bank_id).payload
        with self.assertRaisesRegex(OdooError, "exceeds") as overpayment:
            OdooConnector.call_api("api/account/move/payment", {**payment, "amount": "6.00", "x_care_id": str(uuid4())})
        self.assertEqual(overpayment.exception.http_status, 400)
        self.assertEqual(flush_billing(), {"sent": 1, "pending": 0})
        self.assert_reconciled(payment)

        for quantity, balance, amount in [(1, 7, 2), (3, 10, 6)]:
            refund = self.return_items(quantity).patient_invoice
            self.assertTrue(refund.is_refund)
            self.assertEqual(refund.total_gross, -amount)
            refund_id = self.collect(refund, amount, method="cash")
            payout = BillingEvent.objects.get(document_id=refund_id).payload
            self.assertEqual((payout["payment_mode"], Decimal(payout["amount"])), ("send", amount))
            self.assertEqual(flush_billing(), {"sent": 2, "pending": 0})
            self.assert_reconciled(payout)
            self.check_balance(balance, 1)

        # A partly settled invoice is distinct from an incomplete transaction.
        incomplete = self.collect(invoice, 1, outcome="partial")
        adjustment = self.collect(invoice, 1, reconciliation_type="adjustment")
        self.assertFalse(BillingEvent.objects.filter(document_id__in=[incomplete, adjustment]).exists())

        cancel_url = reverse(
            "payment_reconciliation-cancel-payment-reconciliation",
            kwargs={"facility_external_id": self.facility.external_id, "external_id": bank_id},
        )
        response = self.client.post(cancel_url, {"reason": "cancelled"}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(flush_billing(), {"sent": 0, "pending": 1})
        event = BillingEvent.objects.get(sent_at=None)
        self.assertEqual(event.operation, BillingEvent.Operation.CANCEL_PAYMENT)
        self.assertIsNotNone(event.failed_at)
        self.assert_reconciled(payment)

    def assert_reconciled(self, payload):
        # Replay the same external ID to read the payment state without direct Odoo database access.
        event = BillingEvent.objects.get(document_id=payload["x_care_id"], operation=BillingEvent.Operation.PAYMENT)
        payment = OdooConnector.call_api("api/account/move/payment", payload)["payment"]
        self.assertEqual(payment, {"id": event.odoo_id, "state": "reconciled"})
