from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from care.emr.models.inventory_item import InventoryItem
from care.emr.models.product import Product
from django.test import TestCase
from django.utils import timezone
from model_bakery import baker

from care_odoo_community.connector.connector import OdooConnector, OdooError
from care_odoo_community.inventory.provisioning import sync_stores
from care_odoo_community.inventory.sync import reconcile, sync_inventory
from care_odoo_community.models import KnowledgeEntry, OdooStore
from care_odoo_community.settings import plugin_settings


class ReceiptTests(TestCase):
    def setUp(self):
        self.enterContext(patch.object(plugin_settings, "CARE_ODOO_INVENTORY_SYNC", True))
        self.api = self.enterContext(patch.object(OdooConnector, "call_api", side_effect=self.request))
        self.facility = baker.make("facility.Facility", created_by=baker.make("users.User"))
        self.store = self.location()
        self.knowledge = baker.make(
            "emr.ProductKnowledge",
            facility=self.facility,
            status="active",
            product_type="medication",
            name="Example tablets",
            base_unit={"system": "http://unitsofmeasure.org", "code": "{tbl}"},
        )
        self.line = {
            "facility_id": str(self.facility.external_id),
            "knowledge_id": str(self.knowledge.external_id),
            "product_id": str(uuid4()),
            "location_id": str(self.store.external_id),
            "odoo_location_id": self.store.pk,
            "odoo_product_id": 318,
            "unit_system": "http://unitsofmeasure.org",
            "unit_code": "{tbl}",
            "quantity": "20.000000",
            "lot_number": "L1",
            "expiration_date": (timezone.now() + timedelta(days=150)).isoformat(),
        }
        self.lines = []
        self.shelves = {str(self.store.external_id): self.store.pk}

    def location(self):
        return baker.make("emr.FacilityLocation", facility=self.facility, status="active", inventory_usage="store")

    def request(self, endpoint, data):
        if endpoint == "api/care/inventory/stores":
            return {
                "items": [
                    {"location_id": row["location_id"], "odoo_location_id": self.shelves[row["location_id"]]}
                    for row in data["items"]
                ]
            }
        if endpoint == "api/care/inventory/knowledge":
            return {
                "items": [
                    {"knowledge_id": row["knowledge_id"], "product_id": 318, "revision": row["revision"]}
                    for row in data["items"]
                ]
            }
        self.assertEqual(endpoint, "api/care/inventory/snapshot")
        return {"items": self.lines}

    def test_sync_empty_store_then_partial_receipts_two_shelves_and_zero(self):
        self.assertEqual(sync_inventory()["stores"]["connected"], 1)
        self.assertEqual(KnowledgeEntry.objects.get().odoo_id, 318)
        self.assertFalse(Product.objects.exists())
        self.lines = [self.line]
        self.assertEqual(sync_inventory()["refreshed"], 1)
        product = Product.objects.get()
        self.assertEqual(product.product_knowledge, self.knowledge)
        self.assertEqual(product.batch, {"lot_number": "L1"})
        self.assertEqual(product.expiration_date.isoformat(), self.line["expiration_date"])
        self.assertEqual(InventoryItem.objects.get().net_content, 20)
        self.assertIsNone(product.charge_item_definition_id)
        second = self.location()
        self.shelves[str(second.external_id)] = second.pk
        self.lines = [
            {**self.line, "quantity": "17.00"},
            {**self.line, "location_id": str(second.external_id), "odoo_location_id": second.pk, "quantity": "3"},
        ]
        for _ in range(2):
            self.assertEqual(sync_inventory()["refreshed"], 2)
        self.assertEqual(Product.objects.count(), 1)
        self.assertEqual(InventoryItem.objects.get(location=second).net_content, 3)
        self.assertEqual(InventoryItem.objects.get(location=self.store).net_content, 17)
        self.lines = [{**self.line, "quantity": "0"}]
        reconcile()
        self.assertFalse(InventoryItem.objects.exclude(net_content=0).exists())

    def test_incorrect_identity_or_duplicate_rolls_back_new_product(self):
        sync_inventory()
        for changes in [
            {"odoo_location_id": self.store.pk + 1},
            {"odoo_product_id": 42},
            {"knowledge_id": str(uuid4())},
            {"facility_id": str(uuid4())},
            {"lot_number": ""},
            {"unit_code": "{box}"},
            {"unit_system": "other"},
        ]:
            self.lines = [{**self.line, **changes}]
            with self.assertRaises(OdooError):
                reconcile()
            self.assertFalse(Product.objects.exists())
        self.lines = [self.line, {**self.line, "product_id": str(uuid4())}]
        with self.assertRaises(OdooError):
            reconcile()
        self.assertFalse(Product.objects.exists())

    def test_missing_or_expired_or_retired_stock_never_dispensable(self):
        self.lines = [{**self.line, "expiration_date": None}]
        sync_inventory()
        self.assertEqual(InventoryItem.objects.get().net_content, 0)
        self.lines = [self.line]
        reconcile()
        self.assertEqual(InventoryItem.objects.get().net_content, 20)
        self.knowledge.status = "inactive"
        self.knowledge.save()
        reconcile()
        self.assertEqual(InventoryItem.objects.get().net_content, 0)

    def test_native_stores_and_unexpected_shelves_are_not_claimed(self):
        occupied, busy = self.location(), self.location()
        product = baker.make("emr.Product", facility=self.facility, product_knowledge=self.knowledge)
        baker.make("emr.InventoryItem", location=occupied, product=product, net_content=12)
        baker.make("emr.DeliveryOrder", destination=busy, status="pending", origin=None)
        self.assertEqual(sync_stores(), {"connected": 1, "skipped": 2})
        self.assertEqual(OdooStore.objects.get().location, self.store)
        self.location()
        self.api.side_effect = None
        self.api.return_value = {"items": [{"location_id": str(uuid4()), "odoo_location_id": 150}]}
        with self.assertRaises(OdooError):
            sync_stores()
        self.assertEqual(OdooStore.objects.count(), 1)
