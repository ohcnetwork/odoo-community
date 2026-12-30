"""Run with the paired inventory fixture in docs/inventory-care.md and a working CARE Redis."""

from copy import deepcopy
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
    price_components = [
        {"monetary_component_type": "base", "amount": "2.50"},
        {"monetary_component_type": "discount", "factor": "20", "code": {"code": "RELIEF", "display": "Relief"}},
        {
            "monetary_component_type": "tax",
            "factor": "10",
            "code": {"code": "SALE", "display": "CARE fixture sales tax"},
        },
    ]
    unit_net = Decimal("2.00")
    unit_total = Decimal("2.20")

    def assert_invoice_line(self, invoice, quantity):
        super().assert_invoice_line(invoice, quantity)
        components = {c["monetary_component_type"]: Decimal(c["amount"]) for c in invoice.total_price_components}
        units = -quantity if invoice.is_refund else quantity
        self.assertEqual(components["base"], Decimal("2.50") * units)
        self.assertEqual(components["discount"], Decimal("0.50") * units)
        self.assertEqual(components["tax"], Decimal("0.20") * units)
        payload = BillingEvent.objects.get(document_id=invoice.external_id).payload
        line = payload["invoice_items"][0]
        (discount,) = line["discounts"]
        self.assertEqual(Decimal(discount["disc_amt"]), components["discount"])
        (tax,) = line["product_data"]["taxes"]
        self.assertEqual((tax["tax_name"], Decimal(tax["tax_percentage"])), ("CARE fixture sales tax", 10))

    def reject(self, path, payload):
        with self.assertRaises(OdooError) as rejected:
            OdooConnector.call_api(path, payload)
        self.assertEqual(rejected.exception.http_status, 400)

    def test_split_payment_partial_returns_and_reconciled_cancellation(self):
        self.assertFalse(plugin_settings.CARE_ODOO_CASH_SESSIONS)
        response = self.client.post(reverse("medication-dispense-list"), self.dispense_data, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.check_balance(6, 1)
        invoice = self.issue_invoice(response.data["id"])
        self.assertEqual(invoice.total_gross, 9)  # 10 less 2 discount plus 0.80 tax, rounded up.
        sale = BillingEvent.objects.get(document_id=invoice.external_id).payload

        # Failed imports must roll back, permitting the real event to use the same identity.
        unmapped = deepcopy(sale)
        unmapped["invoice_items"][0]["product_data"]["taxes"][0]["tax_name"] = "Unconfigured test tax"
        self.reject("api/account/move", unmapped)
        self.reject("api/account/move", {**sale, "invoice_items": sale["invoice_items"] * 2})
        self.reject("api/account/move", {**sale, "care_total": "8.80"})
        # 2.51 also rounds to a nine-unit invoice. The line must still balance before rounding.
        mispriced = deepcopy(sale)
        mispriced["invoice_items"][0]["sale_price"] = "2.51"
        self.reject("api/account/move", mispriced)
        self.assertEqual(flush_billing(), {"sent": 1, "pending": 0})
        self.assert_posted(sale)
        changed = deepcopy(sale)
        changed["invoice_items"][0]["x_care_id"] = str(uuid4())
        self.reject("api/account/move", changed)
        self.assert_posted(sale)

        cash_id = self.collect(invoice, 5, method="cash", returned_amount="2.00")
        cash = BillingEvent.objects.get(document_id=cash_id).payload
        self.assertEqual((cash["journal_input"], Decimal(cash["amount"])), ("cash", 3))
        self.assertEqual(flush_billing(), {"sent": 1, "pending": 0})

        self.reject("api/account/move/payment", {**cash, "amount": "2.00"})

        # Odoo must reject 7 against the remaining 6, then settle the exact bank balance.
        bank_id = self.collect(invoice, 6)
        payment = BillingEvent.objects.get(document_id=bank_id).payload
        with self.assertRaisesRegex(OdooError, "exceeds") as overpayment:
            OdooConnector.call_api("api/account/move/payment", {**payment, "amount": "7.00", "x_care_id": str(uuid4())})
        self.assertEqual(overpayment.exception.http_status, 400)
        self.assertEqual(flush_billing(), {"sent": 1, "pending": 0})
        self.assert_reconciled(cash)
        self.assert_reconciled(payment)

        self.assertEqual(Decimal(cash["amount"]) + Decimal(payment["amount"]), invoice.total_gross)
        self.reject("api/account/move/payment", {**payment, "x_care_id": str(uuid4())})

        refunds = []
        for quantity, balance, amount in [(1, 7, 2), (3, 10, 7)]:
            refund = self.return_items(quantity).patient_invoice
            self.assertTrue(refund.is_refund)
            self.assertEqual(refund.total_gross, -amount)
            refunds.append(refund)
            credit = BillingEvent.objects.get(document_id=refund.external_id).payload
            refund_id = self.collect(refund, amount, method="cash")
            payout = BillingEvent.objects.get(document_id=refund_id).payload
            self.assertEqual((payout["payment_mode"], Decimal(payout["amount"])), ("send", amount))
            self.assertEqual(flush_billing(), {"sent": 2, "pending": 0})
            self.assert_posted(credit)
            self.assert_reconciled(payout)
            self.reject("api/account/move/payment", {**payout, "payment_mode": "receive", "x_care_id": str(uuid4())})
            self.check_balance(balance, 1)

        self.assertEqual(sum(refund.total_net for refund in refunds), -invoice.total_net)
        self.assertEqual(sum(refund.total_gross for refund in refunds), -invoice.total_gross)
        for operation, count in ((BillingEvent.Operation.INVOICE, 3), (BillingEvent.Operation.PAYMENT, 4)):
            posted = BillingEvent.objects.filter(operation=operation, sent_at__isnull=False)
            self.assertEqual(posted.count(), count)
            self.assertEqual(posted.values("odoo_id").distinct().count(), count)
        self.assertEqual(flush_billing(), {"sent": 0, "pending": 0})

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
