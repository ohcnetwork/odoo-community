"""Exercise payment validation at the CARE transaction and outbox boundary."""

from decimal import Decimal
from unittest.mock import patch

from care.emr.models.payment_reconciliation import PaymentReconciliation
from django.db import transaction
from django.test import TestCase, override_settings
from model_bakery import baker

from care_odoo_community.connector.connector import OdooError
from care_odoo_community.models import BillingEvent
from care_odoo_community.settings import plugin_settings


@override_settings(ACCOUNTING_PRECISION=2, INVOICE_FINAL_AMOUNT_PRECISION=0)
class PaymentGuardTests(TestCase):
    def setUp(self):
        self.enterContext(patch.object(plugin_settings, "CARE_ODOO_BILLING_SYNC", True))
        self.facility = baker.make("facility.Facility", created_by=baker.make("users.User"))
        self.account = baker.make("emr.Account", facility=self.facility, patient=baker.make("emr.Patient"))

    def target(self, status="issued", **overrides):
        # Previously issued invoices can predate the installation of the plugin.
        with patch.object(plugin_settings, "CARE_ODOO_BILLING_SYNC", False):
            return baker.make(
                "emr.Invoice",
                facility=self.facility,
                account=self.account,
                patient=overrides.pop("patient", self.account.patient),
                status=status,
                **overrides,
            )

    def record(self, amount, target=None, *, refund=False):
        with transaction.atomic():
            payment = PaymentReconciliation.objects.create(
                facility=self.facility,
                account=self.account,
                target_invoice=target,
                status="active",
                issuer_type="patient",
                outcome="complete",
                reconciliation_type="payment",
                kind="deposit",
                method="ddpo",
                tendered_amount=abs(Decimal(amount)),
                returned_amount=0,
                amount=Decimal(amount),
                is_credit_note=refund,
            )
        return BillingEvent.objects.get(document_id=payment.external_id).payload

    def test_unrepresentable_receipts_and_refunds_roll_back_before_enqueue(self):
        for amount, refund in (("0.000001", False), ("12.345000", False), ("-2.010001", True)):
            with self.subTest(amount=amount), self.assertRaisesMessage(OdooError, "accounting precision"):
                self.record(amount, self.target(is_refund=refund), refund=refund)
        self.assertFalse(PaymentReconciliation.objects.exists())
        self.assertFalse(BillingEvent.objects.exists())

    def test_currency_precision_applies_to_advances_and_balanced_invoices(self):
        receipt = self.record("1.230000", self.target("balanced"))
        self.assertEqual(Decimal(receipt["amount"]), Decimal("1.23"))
        self.assertEqual(receipt["payment_mode"], "receive")
        with override_settings(ACCOUNTING_PRECISION=3):
            advance = self.record("0.001000")
            self.assertNotIn("journal_x_care_id", advance)
            self.assertEqual(Decimal(advance["amount"]), Decimal("0.001"))
            with self.assertRaisesMessage(OdooError, "accounting precision"):
                self.record("0.001001")

    def test_refund_direction_matches_the_target_document(self):
        credit = self.target(is_refund=True)
        for invoice, refund in ((credit, False), (self.target(), True)):
            with self.assertRaisesMessage(OdooError, "credit note"):
                self.record("1.00", invoice, refund=refund)
        self.assertFalse(BillingEvent.objects.exists())
        for amount in ("1.25", "-1.25"):
            payload = self.record(amount, credit, refund=True)
            self.assertEqual(payload["payment_mode"], "send")
            self.assertEqual(Decimal(payload["amount"]), Decimal("1.25"))
            self.assertEqual(payload["journal_x_care_id"], str(credit.external_id))

    def test_invalid_target_is_never_treated_as_an_advance(self):
        for status in ("draft", "cancelled", "entered_in_error"):
            with self.subTest(status=status), self.assertRaisesMessage(OdooError, "Issue"):
                self.record("1.00", self.target(status))
        with self.assertRaisesMessage(OdooError, "Issue"):
            self.record("1.00", self.target(deleted=True))
        with self.assertRaisesMessage(OdooError, "patient"):
            self.record("1.00", self.target(patient=baker.make("emr.Patient")))
        self.assertFalse(BillingEvent.objects.exists())
