import os
from decimal import Decimal
from unittest import mock, skipUnless

from care.emr.models.account import Account
from care.emr.models.charge_item import ChargeItem
from care.emr.models.invoice import Invoice
from care.emr.models.payment_reconciliation import PaymentReconciliation
from care.utils.tests.base import CareAPITestBase
from django.db import transaction
from django.utils import timezone
from model_bakery import baker

from care_odoo_community.billing import flush_billing
from care_odoo_community.connector.connector import OdooConnectionError, OdooConnector
from care_odoo_community.models import BillingEvent
from care_odoo_community.settings import plugin_settings


class PatientBillingCase(CareAPITestBase):
    def setUp(self):
        super().setUp()
        patch = mock.patch.object(plugin_settings, "CARE_ODOO_BILLING_SYNC", True)
        patch.start()
        self.addCleanup(patch.stop)
        facility = self.create_facility(user=self.create_super_user())
        patient = self.create_patient(name="Example Patient")
        account = baker.make(Account, facility=facility, patient=patient)
        self.invoice = baker.make(
            Invoice,
            facility=facility,
            patient=patient,
            account=account,
            status="draft",
            number="CARE-1",
            issue_date=timezone.now(),
            total_gross=Decimal("4.20"),
        )
        baker.make(
            ChargeItem,
            title="Consultation",
            paid_invoice=self.invoice,
            facility=facility,
            patient=patient,
            account=account,
            quantity=2,
            unit_price_components=[{"monetary_component_type": "base", "amount": "2.10"}],
        )

    def issue(self):
        self.invoice.status = "issued"
        self.invoice.save()

    def payment(self, **overrides):
        return baker.make(
            PaymentReconciliation,
            **{
                "account": self.invoice.account,
                "target_invoice": self.invoice,
                "facility": self.invoice.facility,
                "issuer_type": "patient",
                "method": "ddpo",
                "amount": Decimal("4.20"),
                "reconciliation_type": "payment",
                "status": "active",
                "payment_datetime": timezone.now(),
                **overrides,
            },
        )


class InvoiceTests(PatientBillingCase):
    @mock.patch.object(OdooConnector, "call_api")
    def test_rollback_discards_invoice(self, call_api):
        with transaction.atomic():
            self.issue()
            self.assertEqual(BillingEvent.objects.count(), 1)
            transaction.set_rollback(True)
        self.assertFalse(BillingEvent.objects.exists())
        call_api.assert_not_called()

    @mock.patch.object(OdooConnector, "call_api")
    def test_replay_and_cancellation(self, call_api):
        self.issue()
        self.invoice.save(update_fields=["meta"])
        self.issue()
        self.invoice.status = "cancelled"
        self.invoice.save()
        self.assertEqual(BillingEvent.objects.count(), 2)
        call_api.assert_not_called()
        call_api.side_effect = OdooConnectionError("down")
        self.assertEqual(flush_billing(), {"sent": 0, "pending": 2})
        call_api.assert_called_once()
        payload = call_api.call_args.args[1]
        self.assertEqual(Decimal(payload["care_total"]), Decimal("4.20"))
        self.assertEqual(set(payload["partner_data"]), {"x_care_id", "partner_type", "name"})
        self.assertNotIn("doctor", payload)
        call_api.side_effect = None
        call_api.return_value = {"invoice": {"id": 32, "name": "ODOO-1"}}
        self.assertEqual(flush_billing(), {"sent": 2, "pending": 0})
        self.assertEqual(call_api.call_args_list[1].args[1], payload)
        self.assertEqual(call_api.call_args.args[0], "api/account/move/return")
        self.assertFalse(BillingEvent.objects.exclude(payload={}).exists())
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.number, "CARE-1")

    @mock.patch.object(OdooConnector, "call_api")
    def test_payment_waits_for_invoice_and_cancellation_follows_payment(self, call_api):
        self.issue()
        payment = self.payment()
        payment.save()
        payment.status = "cancelled"
        payment.save()
        call_api.side_effect = [
            {"invoice": {"id": 10}},
            {"payment": {"id": 11}},
            {"payment": {"id": 11}},
        ]
        self.assertEqual(flush_billing(), {"sent": 3, "pending": 0})
        self.assertEqual(
            [call.args[0] for call in call_api.call_args_list],
            ["api/account/move", "api/account/move/payment", "api/account/move/payment/cancel"],
        )
        payload = call_api.call_args_list[1].args[1]
        self.assertEqual(payload["journal_x_care_id"], str(self.invoice.external_id))
        self.assertEqual(payload["journal_input"], "bank")
        self.assertEqual(payload["payment_mode"], "receive")
        self.assertEqual(Decimal(payload["amount"]), Decimal("4.20"))
        self.assertNotIn("counter_data", payload)

    def test_non_patient_and_adjustment_payments_stay_in_care(self):
        self.payment(issuer_type="organization")
        self.payment(reconciliation_type="adjustment")
        self.assertFalse(BillingEvent.objects.exists())

    def test_refund_is_outbound(self):
        self.payment(is_credit_note=True, amount=Decimal("-2.00"))
        payload = BillingEvent.objects.get().payload
        self.assertEqual(payload["payment_mode"], "send")
        self.assertEqual(Decimal(payload["amount"]), Decimal("2.00"))

    def test_request_strings_are_normalized_before_export(self):
        self.invoice.issue_date = timezone.now().isoformat()
        self.invoice.total_gross = "4.20"
        self.issue()
        self.payment(amount="4.20", payment_datetime=timezone.now().isoformat())
        invoice, payment = BillingEvent.objects.order_by("pk")
        self.assertEqual(Decimal(invoice.payload["care_total"]), Decimal("4.20"))
        self.assertEqual(Decimal(payment.payload["amount"]), Decimal("4.20"))

    def test_unnamed_patient_keeps_a_stable_identity(self):
        patient = self.invoice.patient
        patient.name = ""
        patient.save(update_fields=["name"])
        self.issue()
        data = BillingEvent.objects.get().payload["partner_data"]
        self.assertEqual(data["x_care_id"], str(patient.external_id))
        self.assertTrue(data["name"])

    def test_empty_invoice_date_uses_issue_transition(self):
        self.invoice.issue_date = None
        self.issue()
        expected = timezone.localdate(self.invoice.modified_date).isoformat()
        self.assertEqual(BillingEvent.objects.get().payload["invoice_date"], expected)


@skipUnless(os.getenv("CARE_ODOO_BILLING_E2E") == "1", "Requires a disposable Odoo accounting database")
class LiveBillingTests(PatientBillingCase):
    def setUp(self):
        super().setUp()
        self.assertEqual(plugin_settings.CARE_ODOO_DATABASE, "carebilling")
        self.assertIn(plugin_settings.CARE_ODOO_HOST, {"127.0.0.1", "localhost"})

    def test_patient_invoice_and_payment_replay(self):
        self.issue()
        self.payment()
        invoice_event, payment_event = BillingEvent.objects.order_by("pk")
        self.assertEqual(flush_billing(), {"sent": 2, "pending": 0})
        for event, key, path in (
            (invoice_event, "invoice", "api/account/move"),
            (payment_event, "payment", "api/account/move/payment"),
        ):
            repeat = OdooConnector.call_api(path, event.payload)
            event.refresh_from_db()
            self.assertEqual(event.odoo_id, repeat[key]["id"])
            self.assertFalse(event.payload)

    def test_cancel_an_advance_and_an_unpaid_invoice(self):
        self.issue()
        payment = self.payment(target_invoice=None)
        self.assertEqual(flush_billing(), {"sent": 2, "pending": 0})
        invoice_event, payment_event = BillingEvent.objects.order_by("pk")
        payment.status = "cancelled"
        payment.save()
        self.invoice.status = "cancelled"
        self.invoice.save()
        self.assertEqual(flush_billing(), {"sent": 2, "pending": 0})
        payment_cancel, invoice_cancel = BillingEvent.objects.order_by("pk")[2:]
        self.assertEqual(payment_cancel.odoo_id, payment_event.odoo_id)
        self.assertEqual(invoice_cancel.odoo_id, invoice_event.odoo_id)
