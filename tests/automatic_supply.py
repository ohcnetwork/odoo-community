"""Run from CARE with this directory on PYTHONPATH. See docs/inventory-care.md."""

import os
import subprocess
from pathlib import Path
from unittest import skipUnless
from uuid import UUID

from care.emr.models.inventory_item import InventoryItem
from care.emr.models.product import Product
from care.emr.models.supply_delivery import DeliveryOrder
from care.emr.resources.inventory.supply_delivery.cancel_delivery_order import (
    cancel_supply_deliveries,
)
from care_odoo_community.inventory.sync import reconcile, sync_inventory
from care_odoo_community.models import KnowledgeEntry, OdooStore, StockMove
from care_odoo_community.settings import plugin_settings
from django.urls import reverse
from django.utils import timezone
from model_bakery import baker
from rest_framework.test import APITestCase


@skipUnless(os.environ.get("CARE_ODOO_AUTO_E2E") == "1", "Requires the disposable careverified Odoo database")
class AutomaticSupplyTests(APITestCase):
    def test_receive_transfer_replay_and_dispense(self):
        self.assertEqual(plugin_settings.CARE_ODOO_DATABASE, "careverified")
        self.assertEqual(plugin_settings.CARE_ODOO_HOST, "127.0.0.1")
        self.assertTrue(plugin_settings.CARE_ODOO_INVENTORY_SYNC)
        self.assertFalse(plugin_settings.CARE_ODOO_BILLING_SYNC)
        user = baker.make("users.User", is_superuser=True)
        self.client.force_authenticate(user=user)
        facility = baker.make(
            "facility.Facility",
            name="Test",
            created_by=user,
            external_id=UUID("d6c33d65-cbda-4ede-9acf-11da2271428a"),
        )

        def store(name, ref):
            return baker.make(
                "emr.FacilityLocation",
                name=name,
                facility=facility,
                external_id=UUID(ref),
                status="active",
                inventory_usage="store",
            )

        origin = store("Central", "07cc5230-5308-4d3d-8169-2aa6704c7770")
        destination = store("Ward", "388a1816-fe89-4abd-9658-f07217df2512")
        knowledge = baker.make(
            "emr.ProductKnowledge",
            facility=facility,
            name="Sample tablet",
            status="active",
            slug=f"f-{facility.external_id}-sample-tablet",
            product_type="medication",
            base_unit={"system": "http://unitsofmeasure.org", "code": "{tbl}", "display": "Tablet"},
            external_id=UUID("c08ae2b6-504e-4163-bfbc-8135da97cd94"),
        )
        setup = sync_inventory()
        self.assertEqual(setup["knowledge"]["pending"], 0)
        self.assertEqual(OdooStore.objects.count(), 2)
        self.assertIsNotNone(KnowledgeEntry.objects.get().odoo_id)
        with Path(__file__).with_name("receive_packs.py").open() as script:
            subprocess.run(
                [
                    os.environ.get("ODOO_BIN", "odoo"),
                    "shell",
                    "-d",
                    "careverified",
                    "--no-http",
                    "--max-cron-threads=0",
                ],
                stdin=script,
                timeout=120,
                check=True,
            )

        def balances(stage, expected_source, expected_target):
            actual = {x.location_id: x.net_content for x in InventoryItem.objects.all()}
            pair = actual.get(origin.pk, 0), actual.get(destination.pk, 0)
            self.assertEqual(pair, (expected_source, expected_target), stage)

        reconcile()
        product = Product.objects.get()
        self.assertEqual(product.product_knowledge, knowledge)
        self.assertEqual(product.batch, {"lot_number": "RX-BOX-1"})
        self.assertGreater(product.expiration_date, timezone.now())
        balances("receipt", 20, 0)
        item = InventoryItem.objects.get(location=origin)

        def call(url, body, pk=None):
            path = reverse(url, kwargs={"external_id": pk} if pk else None)
            response = (self.client.put if pk else self.client.post)(path, body, format="json")
            self.assertEqual(response.status_code, 200, response.data)
            return response.data["id"]

        order = baker.make(
            DeliveryOrder,
            origin=origin,
            destination=destination,
            status="in_progress",
            created_by=user,
            updated_by=user,
        )
        line = call(
            "supply_delivery-list",
            {
                "order": str(order.external_id),
                "supplied_inventory_item": str(item.external_id),
                "supplied_item_quantity": 4,
                "status": "in_progress",
                "supplied_item_condition": "normal",
            },
        )
        balances("dispatched", 16, 0)
        reconcile()
        balances("held through refresh", 16, 0)
        call("supply_delivery-detail", {"status": "completed", "supplied_item_condition": "normal"}, line)
        balances("queued", 16, 0)
        self.assertEqual(reconcile()["sent"], 1)
        balances("confirmed", 16, 4)
        # Simulate a missing acknowledgement after the internal move was committed.
        StockMove.objects.update(sent_at=None)
        self.assertEqual(reconcile()["sent"], 1)
        balances("replayed", 16, 4)
        cancel_supply_deliveries(order, "entered_in_error", user)
        self.assertEqual(reconcile()["sent"], 1)
        balances("reversed", 20, 0)
        patient = baker.make("emr.Patient")
        encounter = baker.make("emr.Encounter", patient=patient, facility=facility)
        self.assertEqual(Product.objects.count(), 1)
        dispense = call(
            "medication-dispense-list",
            {
                "patient": str(patient.external_id),
                "encounter": str(encounter.external_id),
                "item": str(item.external_id),
                "location": str(origin.external_id),
                "quantity": 3,
                "status": "completed",
            },
        )
        self.assertEqual(reconcile()["sent"], 1)
        balances("dispensed", 17, 0)
        call("medication-dispense-detail", {"status": "cancelled"}, dispense)
        self.assertEqual(reconcile()["sent"], 1)
        balances("final", 20, 0)
