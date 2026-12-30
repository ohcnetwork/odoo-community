"""Opt-in HTTP integration test. Use the disposable Odoo database in docs/inventory-care.md."""

import os
from unittest import skipUnless
from uuid import UUID

from care.emr.models.inventory_item import InventoryItem
from care.emr.resources.inventory.supply_delivery.cancel_delivery_order import cancel_supply_deliveries
from django.urls import reverse
from model_bakery import baker
from rest_framework.test import APITestCase

from care_odoo_community.inventory.sync import reconcile
from care_odoo_community.models import StockMove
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
        self.assertFalse(plugin_settings.CARE_ODOO_BILLING_SYNC)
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
        patient = baker.make("emr.Patient")
        encounter = baker.make("emr.Encounter", patient=patient, facility=facility)
        self.check_balance(10, 0)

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
        self.check_balance(6, 1)

        # Simulate losing the acknowledgement after Odoo committed the issue.
        StockMove.objects.update(sent_at=None)
        self.check_balance(6, 1)
        order = baker.make("emr.DeliveryOrder", destination=location, patient=patient, status="in_progress")
        response = self.client.post(
            reverse("supply_delivery-list"),
            {
                "order": str(order.external_id),
                "supplied_item": str(product.external_id),
                "supplied_item_quantity": 3,
                "status": "completed",
                "supplied_item_condition": "normal",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.check_balance(9, 1)
        cancel_supply_deliveries(order, "entered_in_error", user)
        self.check_balance(6, 1)
        detail = reverse("medication-dispense-detail", kwargs={"external_id": issue_id})
        response = self.client.put(detail, {"status": "cancelled"}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.check_balance(10, 1)
