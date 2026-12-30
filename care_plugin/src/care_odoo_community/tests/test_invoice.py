import os
from decimal import Decimal
from io import StringIO
from unittest import mock, skipUnless

from care.emr.api.viewsets.base import emr_exception_handler
from care.emr.models.account import Account
from care.emr.models.charge_item import ChargeItem
from care.emr.models.invoice import Invoice
from care.emr.models.payment_reconciliation import PaymentReconciliation
from care.utils.tests.base import CareAPITestBase
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import transaction
from django.test import override_settings
from django.utils import timezone
from model_bakery import baker

from care_odoo_community.billing import flush_billing
from care_odoo_community.connector.connector import OdooConnectionError, OdooConnector, OdooError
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

    def history(self, mode, *options):
        out = StringIO()
        call_command(
            "sync_odoo_history", mode, "--facility", str(self.invoice.facility.external_id), *options, stdout=out
        )
        return out.getvalue()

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
                "outcome": "complete",
                "payment_datetime": timezone.now(),
                **overrides,
            },
        )


class InvoiceTests(PatientBillingCase):
    def test_invalid_charge_data_is_not_returned_to_staff(self):
        base = {"monetary_component_type": "base", "amount": "2.10"}
        tax = {"monetary_component_type": "tax", "code": {"display": "Sales tax"}, "factor": "private input"}
        for components in ([base, tax], [dict(base, amount="private input")]):
            ChargeItem.objects.filter(paid_invoice=self.invoice).update(unit_price_components=components)
            with self.assertRaises(OdooError) as rejected, transaction.atomic():
                self.issue()
            with transaction.atomic():
                response = emr_exception_handler(rejected.exception, {})
            self.assertEqual(response.status_code, 400)
            self.assertEqual(
                response.data,
                {"errors": [{"type": "validation_error", "msg": "Check the invoice charges and patient details"}]},
            )
            self.invoice.refresh_from_db()
            self.assertEqual(self.invoice.status, "draft")
            self.assertFalse(BillingEvent.objects.exists())

    def test_cancellation_requires_the_original_billing_account(self):
        self.issue()
        self.invoice.account = baker.make(Account, facility=self.invoice.facility, patient=self.invoice.patient)
        self.invoice.status = "cancelled"
        with self.assertRaises(OdooError) as rejected, transaction.atomic():
            self.invoice.save()
        self.assertEqual(rejected.exception.detail, ["Use the original billing account to cancel this document"])
        self.assertEqual(BillingEvent.objects.count(), 1)

    @mock.patch.object(OdooConnector, "call_api")
    def test_applied_charge_components_are_checked_before_rounding(self, call_api):
        charge = ChargeItem.objects.get(paid_invoice=self.invoice)
        components = [
            {"monetary_component_type": "base", "amount": "2.10"},
            {"monetary_component_type": "surcharge", "factor": "10"},
            {"monetary_component_type": "discount", "amount": "0.21"},
            {"monetary_component_type": "tax", "factor": "5", "code": {"display": "Sales tax"}},
        ]
        charge.unit_price_components = components
        charge.total_price_components = [
            {**component, "amount": amount}
            for component, amount in zip(components, ("4.20", "0.42", "0.42", "0.21"), strict=True)
        ]
        charge.total_price = Decimal("4.41")
        charge.save()
        self.invoice.total_gross = Decimal("4")
        self.issue()
        payload = BillingEvent.objects.get().payload
        line = payload["invoice_items"][0]
        self.assertEqual(Decimal(line["sale_price"]), Decimal("2.31"))
        self.assertEqual(Decimal(line["care_subtotal"]), Decimal("4.20"))
        self.assertEqual(Decimal(line["care_line_total"]), Decimal("4.41"))
        self.assertEqual(Decimal(line["discounts"][0]["disc_amt"]), Decimal("0.42"))
        self.assertEqual(Decimal(payload["care_total"]), 4)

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
        invoice = call_api.call_args_list[0].args[1]
        for data in (payload, invoice):
            self.assertEqual(data["account_id"], str(self.invoice.account.external_id))
            self.assertEqual(data["facility_id"], str(self.invoice.facility.external_id))
            self.assertNotIn("url", data)
        self.assertEqual(invoice["invoice_number"], "CARE-1")

    def test_non_patient_and_adjustment_payments_stay_in_care(self):
        self.payment(issuer_type="organization")
        self.payment(reconciliation_type="adjustment")
        self.assertFalse(BillingEvent.objects.exists())

    def test_only_complete_payments_can_post(self):
        self.issue()
        self.payment(outcome="error")
        self.payment(outcome="partial")
        queued = self.payment(outcome="queued")
        self.assertEqual(BillingEvent.objects.count(), 1)
        queued.outcome = "complete"
        queued.save(update_fields=["outcome"])
        self.assertEqual(BillingEvent.objects.count(), 2)
        queued.method = "cash"
        with self.assertRaises(OdooError) as rejected:
            queued.save(update_fields=["method"])
        self.assertEqual(
            rejected.exception.detail, ["Cancel this payment and reissue it to change its financial details"]
        )
        queued.refresh_from_db()
        self.assertEqual(queued.method, "ddpo")

    def test_cannot_restate_tender_or_change_after_export(self):
        self.issue()
        payment = self.payment(method="cash", tendered_amount=Decimal("5"), returned_amount=Decimal("0.80"))
        payment.tendered_amount = Decimal("10")
        payment.returned_amount = Decimal("5.80")
        with self.assertRaisesMessage(OdooError, "reissue"):
            payment.save(update_fields=["tendered_amount", "returned_amount"])

    def test_refund_is_outbound(self):
        self.payment(is_credit_note=True, amount=Decimal("-2.00"), target_invoice=None)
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


class HistoryTests(PatientBillingCase):
    @property
    def window(self):
        day = str(timezone.localdate(self.invoice.created_date))
        return ("--start", day, "--end", day)

    @mock.patch.object(OdooConnector, "call_api")
    def test_import_requires_dates_then_previews_and_queues_once(self, api):
        with mock.patch.object(plugin_settings, "CARE_ODOO_BILLING_SYNC", False):
            self.issue()
            self.payment()
            self.payment(issuer_type="organization")
            self.payment(status="cancelled")
            self.payment(outcome="error")
            self.payment(reconciliation_type="adjustment")
        with self.assertRaises(CommandError):
            self.history("billing", "--apply")
        self.assertIn("Preview only — 1 invoices, 1 payments", self.history("billing", *self.window))
        self.assertFalse(BillingEvent.objects.exists())
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            self.assertIn("Queued — 1 invoices, 1 payments", self.history("billing", *self.window, "--apply"))
            self.assertIn("Queued — 0 invoices, 0 payments", self.history("billing", *self.window, "--apply"))
        self.assertEqual(callbacks, [])
        self.assertEqual(
            list(BillingEvent.objects.order_by("pk").values_list("operation", flat=True)), ["invoice", "payment"]
        )
        api.assert_not_called()

    def test_historical_payment_cannot_silently_skip_its_invoice(self):
        with mock.patch.object(plugin_settings, "CARE_ODOO_BILLING_SYNC", False):
            self.payment()
        with self.assertRaisesMessage(CommandError, "invoice first"):
            self.history("billing", *self.window, "--apply")
        self.assertFalse(BillingEvent.objects.exists())

    @mock.patch.object(OdooConnector, "call_api")
    def test_backfill_unlocks_a_payment_received_before_its_historical_invoice(self, api):
        with mock.patch.object(plugin_settings, "CARE_ODOO_BILLING_SYNC", False):
            self.issue()
        self.payment()
        self.history("billing", *self.window, "--apply")
        api.side_effect = [{"invoice": {"id": 2}}, {"payment": {"id": 3}}]
        self.assertEqual(flush_billing(), {"sent": 2, "pending": 0})
        self.assertEqual([c.args[0] for c in api.call_args_list], ["api/account/move", "api/account/move/payment"])

    def test_historical_cash_session_rolls_back_whole_import(self):
        with mock.patch.object(plugin_settings, "CARE_ODOO_BILLING_SYNC", False):
            self.issue()
            self.payment(method="cash")
        with mock.patch.object(plugin_settings, "CARE_ODOO_CASH_SESSIONS", True):
            with self.assertRaisesMessage(CommandError, "cash session"):
                self.history("billing", *self.window, "--apply")
        self.assertFalse(BillingEvent.objects.exists())

    @mock.patch.object(OdooConnector, "call_api")
    def test_links_only_for_acknowledged_documents_and_never_repost(self, api):
        self.issue()
        payment = self.payment()
        self.assertIn("0 invoices, 0 payments", self.history("links", "--apply"))
        api.assert_not_called()
        api.side_effect = [{"invoice": {"id": 13}}, {"payment": {"id": 14}}]
        flush_billing()
        api.reset_mock()
        self.assertIn("1 invoices, 1 payments", self.history("links"))
        api.assert_not_called()
        api.side_effect = [{"document": {"id": 13}}, {"document": {"id": 14}}]
        self.history("links", "--apply")
        self.assertEqual(api.call_count, 2)
        for call, doc in zip(api.call_args_list, (self.invoice, payment), strict=True):
            path, data = call.args
            self.assertEqual(path, "api/care/billing/link")
            self.assertEqual(data["x_care_id"], str(doc.external_id))
            self.assertEqual(data["patient_id"], str(doc.account.patient.external_id))
            self.assertNotIn("amount", data)
            self.assertNotIn("name", data)
        self.assertEqual(api.call_args_list[0].args[1]["invoice_number"], "CARE-1")
        self.assertEqual(BillingEvent.objects.filter(payload={}).count(), 2)
        api.side_effect = [{"document": {"id": 98}}]
        with self.assertRaisesMessage(CommandError, "acknowledgement"):
            self.history("links", "--apply")

    def test_exported_advance_cannot_change_accounts(self):
        advance = self.payment(target_invoice=None)
        advance.account = baker.make(Account, facility=self.invoice.facility, patient=self.invoice.patient)
        with self.assertRaisesMessage(OdooError, "reissue"), transaction.atomic():
            advance.save(update_fields=["account"])
        advance.refresh_from_db()
        self.assertEqual(advance.account_id, self.invoice.account_id)


@skipUnless(os.getenv("CARE_ODOO_BILLING_E2E") == "1", "Requires a disposable Odoo accounting database")
@override_settings(INVOICE_FINAL_AMOUNT_PRECISION=2)
class LiveBillingTests(PatientBillingCase):
    def setUp(self):
        super().setUp()
        self.assertEqual(plugin_settings.CARE_ODOO_DATABASE, "carebilling")
        self.assertIn(plugin_settings.CARE_ODOO_HOST, {"127.0.0.1", "localhost"})

    def test_patient_invoice_and_payment_replay(self):
        call_command("check_odoo_sync", stdout=StringIO())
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
        self.assertIn("Linked — 1 invoices, 1 payments", self.history("links", "--apply"))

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
