"""Opt-in HTTP integration test. Use the disposable Odoo database in docs/inventory-care.md."""

import os
from decimal import Decimal
from io import StringIO
from unittest import skipUnless
from uuid import UUID

from care.emr.models.charge_item import ChargeItem
from care.emr.models.charge_item_definition import ChargeItemDefinition
from care.emr.models.inventory_item import InventoryItem
from care.emr.models.invoice import Invoice
from care.emr.models.medication_dispense import MedicationDispense
from care.emr.models.payment_reconciliation import PaymentReconciliation
from care.emr.resources.inventory.supply_delivery.cancel_delivery_order import cancel_supply_deliveries
from django.core.management import call_command
from django.urls import reverse
from model_bakery import baker
from rest_framework.test import APITestCase

from care_odoo_community.billing import flush_billing
from care_odoo_community.catalog import flush_catalog
from care_odoo_community.connector.connector import OdooConnector
from care_odoo_community.inventory.sync import reconcile
from care_odoo_community.models import BillingEvent, StockMove
from care_odoo_community.settings import plugin_settings


@skipUnless(os.getenv("CARE_ODOO_INVENTORY_E2E") == "1", "Requires a disposable Odoo instance")
class LiveInventoryCase(APITestCase):
    price_components = [{"monetary_component_type": "base", "amount": "2.10"}]
    unit_net = Decimal("2.10")
    unit_total = Decimal("2.10")

    def check_balance(self, expected, sent):
        self.assertEqual(reconcile(), {"pending": 0, "sent": sent, "refreshed": 1})
        self.assertEqual(InventoryItem.objects.get().net_content, expected)

    def setUp(self):
        super().setUp()
        self.assertEqual(plugin_settings.CARE_ODOO_DATABASE, "livestock")
        self.assertIn(plugin_settings.CARE_ODOO_HOST, {"127.0.0.1", "localhost"})
        self.assertTrue(plugin_settings.CARE_ODOO_INVENTORY_SYNC)
        self.assertFalse(plugin_settings.CARE_ODOO_HR_SYNC)
        paired = plugin_settings.CARE_ODOO_PAIRED
        self.assertEqual(plugin_settings.CARE_ODOO_BILLING_SYNC, paired)
        self.assertEqual(plugin_settings.CARE_ODOO_CATALOG_SYNC, paired)
        user = baker.make("users.User", is_superuser=True)
        self.client.force_authenticate(user=user)
        facility = baker.make(
            "facility.Facility", created_by=user, external_id=UUID("610cce26-8f77-4838-9c5e-623559f22708")
        )
        location = baker.make(
            "emr.FacilityLocation",
            facility=facility,
            status="active",
            inventory_usage="store",
            external_id=UUID("432b82c4-c5aa-4732-a39f-297f4647b5e8"),
        )
        knowledge = baker.make(
            "emr.ProductKnowledge",
            facility=facility,
            slug=f"f-{facility.external_id}-live-test",
            name="Test tablet",
            base_unit={"system": "http://unitsofmeasure.org", "code": "{tbl}", "display": "tablet"},
            status="active",
            product_type="medication",
            code={"code": "test", "display": "Test tablet", "system": "https://example.org/codes"},
        )
        product = baker.make(
            "emr.Product",
            facility=facility,
            product_knowledge=knowledge,
            product_type="medication",
            status="active",
            batch={"lot_number": "LIVE-001"},
            external_id=UUID("0da183d0-066b-4a23-ae93-bd6d0493fe44"),
        )
        if paired:
            product.charge_item_definition = ChargeItemDefinition.objects.create(
                facility=facility,
                title="Test tablet dispensing",
                status="active",
                slug=f"f-{facility.external_id}-test-dispensing",
                price_components=self.price_components,
                discount_configuration={"max_applicable": 1, "applicability_order": "total_desc"},
            )
            product.save(update_fields=["charge_item_definition"])
            self.assertEqual(flush_catalog(), {"sent": 1, "pending": 0})
        patient = baker.make("emr.Patient", name="Sample Patient")
        encounter = baker.make("emr.Encounter", patient=patient, facility=facility)
        self.check_balance(10, 0)

        if paired:
            call_command("check_odoo_sync", stdout=StringIO())
        self.user = user
        self.facility = facility
        self.location = location
        self.product = product
        self.patient = patient
        request = baker.make(
            "emr.MedicationRequest",
            patient=patient,
            encounter=encounter,
            requested_product=knowledge,
            status="active",
            intent="order",
            do_not_perform=False,
        )
        self.dispense_data = {
            "authorizing_request": str(request.external_id),
            "patient": str(patient.external_id),
            "encounter": str(encounter.external_id),
            "item": str(InventoryItem.objects.get().external_id),
            "location": str(location.external_id),
            "quantity": 4,
            "status": "completed",
        }

    def request_document(self, name, data, external_id=None):
        kwargs = {"facility_external_id": self.facility.external_id}
        if external_id:
            kwargs["external_id"] = external_id
        method = self.client.put if external_id else self.client.post
        response = method(reverse(name, kwargs=kwargs), data, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        return response.data["id"]

    def issue_invoice(self, issue_id):
        """Use the charge generated by the actual CARE dispense, in the same company as the stock move."""
        charge = ChargeItem.objects.get(service_resource_id=issue_id)
        dispense = MedicationDispense.objects.get(external_id=issue_id)
        self.assertEqual(dispense.charge_item_id, charge.pk)
        self.assertEqual(charge.service_resource, "medication_dispense")
        self.assertEqual(charge.encounter_id, dispense.encounter_id)
        self.assertEqual(charge.patient_id, self.patient.pk)
        self.assertEqual(charge.quantity, dispense.quantity)
        self.assertEqual(charge.total_price, self.unit_total * dispense.quantity)
        invoice = self.request_document(
            "invoice-list",
            {
                "status": "draft",
                "account": str(charge.account.external_id),
                "number": "CARE-PHARMACY",
                "charge_items": [str(charge.external_id)],
            },
        )
        self.assertFalse(BillingEvent.objects.exists())
        self.request_document("invoice-detail", {"status": "issued"}, invoice)
        issued = Invoice.objects.get(external_id=invoice)
        self.assertEqual(issued.charge_items, [charge.pk])
        self.assert_invoice_line(issued, dispense.quantity)
        return issued

    def assert_invoice_line(self, invoice, quantity):
        charge = ChargeItem.objects.get(paid_invoice=invoice)
        signed_units = -quantity if invoice.is_refund else quantity
        self.assertEqual(invoice.charge_items, [charge.pk])
        self.assertEqual(charge.account_id, invoice.account_id)
        self.assertEqual(charge.charge_item_definition_id, self.product.charge_item_definition_id)
        self.assertEqual(charge.quantity, quantity)
        self.assertEqual(charge.total_price, self.unit_total * signed_units)
        self.assertEqual(invoice.total_net, self.unit_net * signed_units)
        event = BillingEvent.objects.get(document_id=invoice.external_id, operation=BillingEvent.Operation.INVOICE)
        payload = event.payload
        self.assertEqual(payload["x_care_id"], str(invoice.external_id))
        self.assertEqual(payload["partner_data"]["x_care_id"], str(self.patient.external_id))
        self.assertEqual(payload["facility_id"], str(self.facility.external_id))
        self.assertEqual(payload["account_id"], str(invoice.account.external_id))
        self.assertEqual(payload["is_refund"], invoice.is_refund)
        self.assertEqual(Decimal(payload["care_total"]), abs(invoice.total_gross))
        (line,) = payload["invoice_items"]
        self.assertEqual(line["x_care_id"], str(charge.external_id))
        self.assertEqual(line["product_data"]["x_care_id"], str(self.product.charge_item_definition.external_id))
        self.assertEqual(Decimal(line["quantity"]), quantity)
        self.assertEqual(Decimal(line["care_subtotal"]), abs(invoice.total_net))
        self.assertEqual(Decimal(line["care_line_total"]), abs(charge.total_price))
        self.assertEqual(
            Decimal(line["sale_price"]) * quantity, Decimal(self.price_components[0]["amount"]) * signed_units
        )

    def assert_posted(self, payload):
        event = BillingEvent.objects.get(document_id=payload["x_care_id"], operation=BillingEvent.Operation.INVOICE)
        self.assertIsNotNone(event.sent_at)
        self.assertEqual(event.payload, {})
        # Replaying the original snapshot also verifies the posted Odoo identity and rounded total.
        invoice = OdooConnector.call_api("api/account/move", payload)["invoice"]
        self.assertEqual((invoice["id"], invoice["name"]), (event.odoo_id, event.odoo_number))
        self.assertEqual(Decimal(str(invoice["amount_total"])), Decimal(payload["care_total"]))

    def collect(self, invoice, tendered, **overrides):
        payment_id = self.request_document(
            "payment_reconciliation-list",
            {
                "status": "active",
                "outcome": "complete",
                "account": str(invoice.account.external_id),
                "target_invoice": str(invoice.external_id),
                "issuer_type": "patient",
                "kind": "deposit",
                "method": "ddpo",
                "reconciliation_type": "payment",
                "tendered_amount": str(tendered),
                "returned_amount": "0.00",
                "is_credit_note": invoice.is_refund,
                **overrides,
            },
        )

        payment = PaymentReconciliation.objects.get(external_id=payment_id)
        self.assertEqual(payment.target_invoice_id, invoice.pk)
        self.assertEqual(payment.amount, payment.tendered_amount - payment.returned_amount)
        if payment.outcome == "complete" and payment.reconciliation_type == "payment":
            payload = BillingEvent.objects.get(document_id=payment_id, operation=BillingEvent.Operation.PAYMENT).payload
            self.assertEqual(payload["x_care_id"], str(payment.external_id))
            self.assertEqual(payload["journal_x_care_id"], str(invoice.external_id))
            self.assertEqual(payload["account_id"], str(invoice.account.external_id))
            self.assertEqual(payload["partner_data"]["x_care_id"], str(self.patient.external_id))
            self.assertEqual(payload["payment_mode"], "send" if invoice.is_refund else "receive")
            self.assertEqual(Decimal(payload["amount"]), abs(payment.amount))
        return payment_id

    def return_items(self, quantity):
        order = baker.make(
            "emr.DeliveryOrder",
            name="Patient return",
            destination=self.location,
            patient=self.patient,
            status="in_progress",
            created_by=self.user,
            updated_by=self.user,
        )
        response = self.client.post(
            reverse("supply_delivery-list"),
            {
                "order": str(order.external_id),
                "supplied_item": str(self.product.external_id),
                "supplied_item_quantity": quantity,
                "status": "completed",
                "supplied_item_condition": "normal",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        if plugin_settings.CARE_ODOO_PAIRED:
            # A return is priced by CARE using the current service definition.
            # A price change after the sale must not create a mismatched credit.
            before = BillingEvent.objects.count()
            service = ChargeItemDefinition.objects.filter(pk=self.product.charge_item_definition_id)
            service.update(
                price_components=[{**self.price_components[0], "amount": "4.50"}, *self.price_components[1:]]
            )
            url = reverse(
                "delivery-order-detail",
                kwargs={"facility_external_id": self.facility.external_id, "external_id": order.external_id},
            )
            rejected = self.client.put(url, {"name": order.name, "status": "completed"}, format="json")
            self.assertContains(rejected, "Return pricing differs", status_code=400)
            order.refresh_from_db()
            self.assertIsNone(order.patient_invoice_id)
            self.assertEqual(BillingEvent.objects.count(), before)
            service.update(price_components=self.price_components)
            self.request_document(
                "delivery-order-detail", {"name": order.name, "status": "completed"}, order.external_id
            )
            order.refresh_from_db()
            self.assert_invoice_line(order.patient_invoice, quantity)
        return order


class LiveInventoryTests(LiveInventoryCase):
    def pay(self, invoice):
        total = abs(invoice.total_gross)
        event = BillingEvent.objects.get(document_id=invoice.external_id)
        self.assertEqual(Decimal(event.payload["care_total"]), total)
        self.collect(invoice, total)
        self.assertEqual(flush_billing(), {"sent": 2, "pending": 0})
        self.assert_posted(event.payload)

    def test_purchase_issue_duplicate_return_and_reversal(self):
        paired = plugin_settings.CARE_ODOO_PAIRED
        issue_url = reverse("medication-dispense-list")
        payload = self.dispense_data
        response = self.client.post(issue_url, {**payload, "quantity": 11}, format="json")
        self.assertContains(response, "does not have enough stock", status_code=400)
        self.assertFalse(StockMove.objects.exists())
        response = self.client.post(issue_url, payload, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        issue_id = response.data["id"]
        self.assertEqual(response.data["item"]["id"], payload["item"])
        self.assertEqual(InventoryItem.objects.get().net_content, 6)
        if paired:
            self.pay(self.issue_invoice(issue_id))
            self.assertEqual(StockMove.objects.count(), 1)
            self.assertEqual(InventoryItem.objects.get().net_content, 6)
        self.check_balance(6, 1)

        # Simulate losing the acknowledgement after Odoo committed the issue.
        StockMove.objects.update(sent_at=None)
        self.check_balance(6, 1)
        order = self.return_items(4 if paired else 3)
        if paired:
            refund = order.patient_invoice
            self.assertTrue(refund.is_refund)
            self.assertEqual(refund.total_gross, -Invoice.objects.get(is_refund=False).total_gross)
            self.pay(refund)
            self.assertEqual(StockMove.objects.count(), 2)
            self.check_balance(10, 1)
            call_command("check_odoo_sync", stdout=StringIO())
            return
        self.check_balance(9, 1)
        cancel_supply_deliveries(order, "entered_in_error", self.user)
        self.check_balance(6, 1)
        detail = reverse("medication-dispense-detail", kwargs={"external_id": issue_id})
        response = self.client.put(detail, {"status": "cancelled"}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.check_balance(10, 1)
