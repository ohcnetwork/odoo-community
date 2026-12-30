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
from care.emr.resources.inventory.supply_delivery.cancel_delivery_order import cancel_supply_deliveries
from django.core.management import call_command
from django.urls import reverse
from model_bakery import baker
from rest_framework.test import APITestCase

from care_odoo_community.billing import flush_billing
from care_odoo_community.catalog import flush_catalog
from care_odoo_community.inventory.sync import reconcile
from care_odoo_community.models import BillingEvent, StockMove
from care_odoo_community.settings import plugin_settings


@skipUnless(os.getenv("CARE_ODOO_INVENTORY_E2E") == "1", "Requires a disposable Odoo instance")
class LiveInventoryTests(APITestCase):
    def check_balance(self, expected, sent):
        self.assertEqual(reconcile(), {"pending": 0, "sent": sent, "refreshed": 1})
        self.assertEqual(InventoryItem.objects.get().net_content, expected)

    def test_purchase_issue_duplicate_return_and_reversal(self):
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
                price_components=[{"monetary_component_type": "base", "amount": "2.10"}],
            )
            product.save(update_fields=["charge_item_definition"])
            self.assertEqual(flush_catalog(), {"sent": 1, "pending": 0})
        patient = baker.make("emr.Patient", name="Sample Patient")
        encounter = baker.make("emr.Encounter", patient=patient, facility=facility)
        self.check_balance(10, 0)

        if paired:
            call_command("check_odoo_sync", stdout=StringIO())
        issue_url = reverse("medication-dispense-list")
        payload = {
            "patient": str(patient.external_id),
            "encounter": str(encounter.external_id),
            "item": str(InventoryItem.objects.get().external_id),
            "location": str(location.external_id),
            "quantity": 4,
            "status": "completed",
        }
        response = self.client.post(issue_url, {**payload, "quantity": 11}, format="json")
        self.assertContains(response, "does not have enough stock", status_code=400)
        self.assertFalse(StockMove.objects.exists())
        response = self.client.post(issue_url, payload, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        issue_id = response.data["id"]
        self.assertEqual(response.data["item"]["id"], payload["item"])
        self.assertEqual(InventoryItem.objects.get().net_content, 6)
        if paired:
            self.bill_dispense(facility, issue_id)
        self.check_balance(6, 1)

        # Simulate losing the acknowledgement after Odoo committed the issue.
        StockMove.objects.update(sent_at=None)
        self.check_balance(6, 1)
        order = baker.make(
            "emr.DeliveryOrder",
            name="Patient return",
            destination=location,
            patient=patient,
            status="in_progress",
            created_by=user,
            updated_by=user,
        )
        response = self.client.post(
            reverse("supply_delivery-list"),
            {
                "order": str(order.external_id),
                "supplied_item": str(product.external_id),
                "supplied_item_quantity": 4 if paired else 3,
                "status": "completed",
                "supplied_item_condition": "normal",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        if paired:
            self.request_document(
                facility, "delivery-order-detail", {"name": order.name, "status": "completed"}, order.external_id
            )
            order.refresh_from_db()
            refund = order.patient_invoice
            self.assertTrue(refund.is_refund)
            self.assertEqual(refund.total_gross, -Invoice.objects.get(is_refund=False).total_gross)
            self.pay(facility, refund)
            self.assertEqual(StockMove.objects.count(), 2)
            self.check_balance(10, 1)
            call_command("check_odoo_sync", stdout=StringIO())
            return
        self.check_balance(9, 1)
        cancel_supply_deliveries(order, "entered_in_error", user)
        self.check_balance(6, 1)
        detail = reverse("medication-dispense-detail", kwargs={"external_id": issue_id})
        response = self.client.put(detail, {"status": "cancelled"}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.check_balance(10, 1)

    def request_document(self, facility, name, data, external_id=None):
        kwargs = {"facility_external_id": facility.external_id}
        if external_id:
            kwargs["external_id"] = external_id
        method = self.client.put if external_id else self.client.post
        response = method(reverse(name, kwargs=kwargs), data, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        return response.data["id"]

    def bill_dispense(self, facility, issue_id):
        """Use the charge generated by the actual CARE dispense, in the same company as the stock move."""
        charge = ChargeItem.objects.get(service_resource_id=issue_id)
        self.assertEqual(charge.total_price, Decimal("8.40"))
        invoice = self.request_document(
            facility,
            "invoice-list",
            {
                "status": "draft",
                "account": str(charge.account.external_id),
                "number": "CARE-PHARMACY",
                "charge_items": [str(charge.external_id)],
            },
        )
        self.assertFalse(BillingEvent.objects.exists())
        self.request_document(facility, "invoice-detail", {"status": "issued"}, invoice)
        self.pay(facility, Invoice.objects.get(external_id=invoice))
        self.assertEqual(StockMove.objects.count(), 1)
        self.assertEqual(InventoryItem.objects.get().net_content, 6)

    def pay(self, facility, invoice):
        total = abs(invoice.total_gross)
        event = BillingEvent.objects.get(document_id=invoice.external_id)
        self.assertEqual(Decimal(event.payload["care_total"]), total)
        self.request_document(
            facility,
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
                "tendered_amount": str(total),
                "returned_amount": "0.00",
                "is_credit_note": invoice.is_refund,
            },
        )
        self.assertEqual(flush_billing(), {"sent": 2, "pending": 0})
