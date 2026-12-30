"""Test the credit guard at CARE's pre-save boundary, before the return order points to its invoice."""

from decimal import Decimal
from unittest.mock import patch

from care.emr.locks.billing import AccountLock
from care.emr.models.invoice import Invoice
from care.emr.resources.charge_item.apply_charge_item_definition import apply_charge_item_definition
from care.utils.rounding.rounding import care_round
from django.test import TestCase, override_settings
from model_bakery import baker
from rest_framework.exceptions import ValidationError

from care_odoo_community.inventory.credits import check_return_credit
from care_odoo_community.models import OdooStock, StockMove
from care_odoo_community.settings import plugin_settings


@override_settings(ACCOUNTING_PRECISION=2, ACCOUNTING_ROUNDING_METHOD="care.utils.rounding.RoundingHalfUp")
class ReturnCreditTests(TestCase):
    def setUp(self):
        for feature in ("INVENTORY_SYNC", "BILLING_SYNC", "CATALOG_SYNC", "HR_SYNC"):
            self.enterContext(patch.object(plugin_settings, f"CARE_ODOO_{feature}", False))
        self.facility = baker.make("facility.Facility", created_by=baker.make("users.User"))
        self.patient = baker.make("emr.Patient")
        self.account = baker.make("emr.Account", facility=self.facility, patient=self.patient)
        self.store = baker.make("emr.FacilityLocation", facility=self.facility, inventory_usage="store")
        self.definition = baker.make(
            "emr.ChargeItemDefinition",
            facility=self.facility,
            price_components=[{"monetary_component_type": "base", "amount": "2.50"}],
        )
        self.product = baker.make("emr.Product", facility=self.facility, charge_item_definition=self.definition)
        self.item = baker.make("emr.InventoryItem", product=self.product, location=self.store)
        self.stock = OdooStock.objects.create(item=self.item)
        self.original = self.issue()

    def charge(self, quantity, *, refund=False, account=None):
        self.definition.refresh_from_db()
        charge = apply_charge_item_definition(
            self.definition,
            self.patient,
            self.facility,
            account=account or self.account,
            quantity=Decimal(quantity),
            reverse=refund,
        )
        charge.status = "billed"
        charge.save()
        invoice = baker.make(
            Invoice,
            facility=self.facility,
            account=charge.account,
            patient=self.patient,
            status="issued",
            is_refund=refund,
            charge_items=[charge.pk],
            total_net=charge.total_price,
            total_gross=care_round(charge.total_price, precision=0),
        )
        charge.paid_invoice = invoice
        charge.save(update_fields=["paid_invoice"])
        return charge

    def issue(self):
        charge = self.charge(2)
        issue = baker.make(
            "emr.MedicationDispense",
            status="completed",
            patient=self.patient,
            location=self.store,
            item=self.item,
            quantity=2,
            charge_item=charge,
            encounter=baker.make("emr.Encounter", facility=self.facility, patient=self.patient),
        )
        charge.service_resource = "medication_dispense"
        charge.service_resource_id = str(issue.external_id)
        charge.save(update_fields=["service_resource", "service_resource_id"])
        StockMove.objects.create(
            stock=self.stock, action="dispense", source_id=issue.external_id, dispense_id=issue.external_id, quantity=2
        )
        return issue

    def credit(self, *issues, account=None):
        # A single return line can allocate one unit to each of several original dispenses.
        order = baker.make("emr.DeliveryOrder", destination=self.store, patient=self.patient, status="in_progress")
        delivery = baker.make(
            "emr.SupplyDelivery",
            order=order,
            supplied_inventory_item=self.item,
            supplied_item=self.product,
            supplied_item_quantity=len(issues),
            status="completed",
            supplied_item_condition="normal",
        )
        for issue in issues:
            StockMove.objects.create(
                stock=self.stock,
                action="return",
                source_id=delivery.external_id,
                dispense_id=issue.external_id,
                quantity=1,
            )
        order.patient_invoice = self.charge(len(issues), refund=True, account=account).paid_invoice
        return order

    def post(self, order):
        with AccountLock(order.patient_invoice.account):
            check_return_credit(order)
            order.status = "completed"
            order.save(update_fields=["patient_invoice", "status"])

    def test_two_half_unit_roundings_cannot_over_refund_the_same_sale(self):
        self.assertEqual(self.original.charge_item.paid_invoice.total_gross, 5)
        first = self.credit(self.original)
        self.assertEqual(first.patient_invoice.total_gross, -3)
        self.post(first)
        second = self.credit(self.original)
        self.assertEqual(second.patient_invoice.total_gross, -3)
        with self.assertRaisesMessage(ValidationError, "exceeds"):
            self.post(second)
        second.refresh_from_db()
        self.assertIsNone(second.patient_invoice_id)

    def test_void_credits_do_not_consume_the_original_sale_limit(self):
        first = self.credit(self.original)
        self.post(first)
        second = self.credit(self.original)
        for status in ("cancelled", "entered_in_error"):
            with self.subTest(status=status), AccountLock(self.account):
                Invoice.objects.filter(pk=first.patient_invoice_id).update(status=status)
                check_return_credit(second)

    def test_changed_unit_price_is_rejected_even_if_final_rounding_hides_it(self):
        self.definition.price_components = [{"monetary_component_type": "base", "amount": "2.55"}]
        self.definition.save(update_fields=["price_components"])
        with self.assertRaisesMessage(ValidationError, "pricing differs"):
            self.post(self.credit(self.original))

    def test_mismatched_billed_units_are_not_prorated(self):
        self.original.quantity = 3
        self.original.save(update_fields=["quantity"])
        with self.assertRaisesMessage(ValidationError, "original billed dispense"):
            self.post(self.credit(self.original))

    def test_another_account_for_the_same_patient_cannot_receive_the_credit(self):
        other = baker.make("emr.Account", facility=self.facility, patient=self.patient)
        with self.assertRaisesMessage(ValidationError, "original billed dispense"):
            self.post(self.credit(self.original, account=other))

    def test_equal_refunds_for_independent_sales_are_valid(self):
        self.post(self.credit(self.original))
        self.post(self.credit(self.issue()))

    def test_one_credit_can_cover_two_invoices_without_counting_it_twice(self):
        second = self.issue()
        credit = self.credit(self.original, second)
        self.assertEqual(credit.patient_invoice.total_gross, -5)
        self.post(credit)
        self.post(self.credit(self.original, second))
