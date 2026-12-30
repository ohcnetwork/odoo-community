from io import StringIO
from unittest.mock import patch
from uuid import uuid4

from care.emr.models.product_knowledge import ProductKnowledge
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import transaction
from django.test import TestCase
from model_bakery import baker
from rest_framework.exceptions import ValidationError

from care_odoo_community.connector.connector import OdooConnectionError, OdooConnector, OdooError
from care_odoo_community.inventory.knowledge import sync_knowledge
from care_odoo_community.models import KnowledgeEntry, OdooStock
from care_odoo_community.settings import plugin_settings

UNIT = {"system": "http://unitsofmeasure.org", "code": "{tbl}", "display": "Tablet"}


class KnowledgeTests(TestCase):
    def setUp(self):
        self.facility = baker.make("facility.Facility", created_by=baker.make("users.User"))
        enabled = patch.object(plugin_settings, "CARE_ODOO_INVENTORY_SYNC", True)
        enabled.start()
        self.addCleanup(enabled.stop)
        api = patch.object(OdooConnector, "call_api", side_effect=self.ack)
        self.api = api.start()
        self.addCleanup(api.stop)
        self.product_ids = {}

    def ack(self, endpoint, data):
        self.assertEqual(endpoint, "api/care/inventory/knowledge")
        self.assertLessEqual(len(data["items"]), 100)
        return {
            "items": [
                {
                    "knowledge_id": item["knowledge_id"],
                    "revision": item["revision"],
                    "product_id": self.product_ids.setdefault(item["knowledge_id"], len(self.product_ids) + 1),
                }
                for item in data["items"]
            ]
        }

    def create(self, **values):
        defaults = dict(
            slug="i-example", product_type="medication", status="active", name="Paracetamol", base_unit=UNIT
        )
        return ProductKnowledge.objects.create(**(defaults | values))

    @property
    def last_items(self):
        return self.api.call_args.args[1]["items"]

    def test_disabled_and_rollback_never_export(self):
        with patch.object(plugin_settings, "CARE_ODOO_INVENTORY_SYNC", False):
            self.create()
            self.assertIsNone(sync_knowledge())
            with self.assertRaises(CommandError):
                call_command("sync_odoo_knowledge")
        with transaction.atomic():
            self.create()
            transaction.set_rollback(True)
        self.api.assert_not_called()
        self.assertFalse(KnowledgeEntry.objects.exists())

    def test_global_and_facility_payload_is_minimal_and_stable(self):
        global_item = self.create()
        self.create(status="draft")
        self.create(status="retired")
        scoped = self.create(
            facility=self.facility,
            product_type="consumable",
            base_unit={**UNIT, "display": None},
            alternate_identifier="MY-SKU",
            code={"code": "123", "system": "https://example.org/medicines"},
        )
        self.assertEqual(KnowledgeEntry.objects.count(), 2)
        self.api.assert_not_called()
        self.assertEqual(sync_knowledge(), {"sent": 2, "pending": 0})
        first, second = self.last_items
        self.assertEqual(
            first,
            {
                "knowledge_id": str(global_item.external_id),
                "facility_id": None,
                "name": global_item.name,
                "slug": global_item.slug,
                "alternate_identifier": "",
                "code": "",
                "code_system": "",
                "product_type": "medication",
                "unit_system": UNIT["system"],
                "unit_code": UNIT["code"],
                "unit_display": "Tablet",
                "active": True,
                "revision": 1,
            },
        )
        self.assertEqual(second["knowledge_id"], str(scoped.external_id))
        self.assertEqual(second["facility_id"], str(self.facility.external_id))
        self.assertEqual(second["unit_display"], UNIT["code"])
        self.assertEqual(second["product_type"], "consumable")
        self.assertEqual(second["alternate_identifier"], "MY-SKU")
        self.assertEqual(second["code"], "123")
        self.assertEqual(sync_knowledge(), {"sent": 0, "pending": 0})
        self.api.assert_called_once()

    def test_partial_saves_coalesce_and_retirement_keeps_variant(self):
        source = self.create()
        sync_knowledge()
        source.name = "Updated name"
        source.base_unit = {**UNIT, "display": "Revised label"}
        source.save(update_fields=["name"])
        entry = KnowledgeEntry.objects.get()
        self.assertEqual(entry.payload["unit_display"], "Tablet")
        self.assertEqual(entry.revision, 2)
        source.save(update_fields=["name"])
        source.save(update_fields=["base_unit"])
        source.status = "retired"
        source.save(update_fields=["status"])
        sync_knowledge()
        payload = self.last_items[0]
        self.assertEqual(payload["revision"], 4)
        self.assertEqual(payload["unit_display"], "Revised label")
        self.assertEqual(payload["name"], "Updated name")
        self.assertFalse(payload["active"])
        source.status = "active"
        source.save()
        sync_knowledge()
        self.assertTrue(self.last_items[0]["active"])
        self.assertEqual(KnowledgeEntry.objects.get().odoo_id, entry.odoo_id)
        source.delete()
        sync_knowledge()
        self.assertFalse(self.last_items[0]["active"])

    def test_hard_delete_and_missed_deletes_reuse_last_payload(self):
        first, second = self.create(), self.create()
        sync_knowledge()
        ProductKnowledge.objects.filter(pk=first.pk).delete()
        with patch.object(plugin_settings, "CARE_ODOO_INVENTORY_SYNC", False):
            ProductKnowledge.objects.filter(pk=second.pk).delete()
        self.assertEqual(KnowledgeEntry.objects.filter(sent_at=None).count(), 1)
        self.assertEqual(sync_knowledge(), {"sent": 2, "pending": 0})
        for item in self.last_items:
            self.assertEqual(item["revision"], 2)
            self.assertFalse(item["active"])
            self.assertEqual(item["unit_code"], UNIT["code"])
        self.assertEqual(sync_knowledge()["sent"], 0)

    def test_backfill_batches_and_recovers_bulk_edits(self):
        ProductKnowledge.objects.bulk_create(
            [
                ProductKnowledge(
                    slug=f"i-product-{i}",
                    name=f"Product {i}",
                    product_type="medication",
                    base_unit=UNIT,
                    status="active",
                )
                for i in range(101)
            ]
        )
        self.assertEqual(sync_knowledge(), {"sent": 101, "pending": 0})
        self.assertEqual([len(c.args[1]["items"]) for c in self.api.call_args_list], [100, 1])
        ProductKnowledge.objects.filter(name="Product 0").update(deleted=True)
        ProductKnowledge.objects.filter(name="Product 1").update(name="Revised")
        self.assertEqual(sync_knowledge(), {"sent": 2, "pending": 0})
        self.assertEqual(
            {(item["active"], item["name"]) for item in self.last_items}, {(False, "Product 0"), (True, "Revised")}
        )

    def test_bad_units_remain_pending_without_blocking_other_items(self):
        invalid = [self.create(base_unit=unit) for unit in (None, {}, "tablet", {"code": "tablet"}, {"system": "x"})]
        self.create()
        with self.assertRaisesRegex(CommandError, "5 Product Knowledge records still pending"):
            call_command("sync_odoo_knowledge", stdout=StringIO())
        self.assertEqual(len(self.last_items), 1)
        self.assertEqual(KnowledgeEntry.objects.filter(failed_at__isnull=False).count(), 5)
        for source in invalid:
            source.base_unit = UNIT
            source.save(update_fields=["base_unit"])
        self.assertEqual(sync_knowledge(), {"sent": 5, "pending": 0})
        self.assertEqual(self.last_items[0]["revision"], 2)

    def test_guards_and_bulk_repair_preserve_existing_identity(self):
        source = self.create()
        sync_knowledge()
        for field, value in (
            ("base_unit", {**UNIT, "code": "mL"}),
            ("external_id", uuid4()),
            ("facility", self.facility),
            ("product_type", "consumable"),
        ):
            source.refresh_from_db()
            setattr(source, field, value)
            with self.assertRaises(ValidationError):
                source.save(update_fields=[field])
        ProductKnowledge.objects.filter(pk=source.pk).update(facility=self.facility)
        self.assertEqual(sync_knowledge(), {"sent": 0, "pending": 1})
        self.assertEqual(sync_knowledge(), {"sent": 0, "pending": 1})
        self.api.assert_called_once()
        entry = KnowledgeEntry.objects.get()
        self.assertIsNone(entry.payload["facility_id"])
        self.assertEqual(entry.revision, 2)
        source.refresh_from_db()
        source.facility = None
        source.save(update_fields=["facility"])
        self.assertEqual(sync_knowledge(), {"sent": 1, "pending": 0})
        self.assertEqual(self.last_items[0]["revision"], 3)
        self.assertNotIn("_conflict", self.last_items[0])

    def test_managed_stock_protects_knowledge_before_backfill(self):
        with patch.object(plugin_settings, "CARE_ODOO_INVENTORY_SYNC", False):
            source = self.create(facility=self.facility)
            product = baker.make("emr.Product", facility=self.facility, product_knowledge=source)
            location = baker.make("emr.FacilityLocation", facility=self.facility)
            item = baker.make("emr.InventoryItem", product=product, location=location)
            OdooStock.objects.create(item=item)
        source.base_unit = {**UNIT, "code": "mL"}
        with self.assertRaises(ValidationError):
            source.save(update_fields=["base_unit"])
        source.refresh_from_db()
        with self.assertRaises(ValidationError):
            source.delete()

    def test_stale_acknowledgement_does_not_clear_new_revision(self):
        source = self.create()

        def interleaved_update(endpoint, data):
            source.name = "New"
            source.save(update_fields=["name"])
            return self.ack(endpoint, data)

        self.api.side_effect = interleaved_update
        self.assertEqual(sync_knowledge(), {"sent": 0, "pending": 1})
        self.api.side_effect = self.ack
        self.assertEqual(sync_knowledge(), {"sent": 1, "pending": 0})
        self.assertEqual(self.last_items[0]["revision"], 2)
        self.assertEqual(self.last_items[0]["name"], "New")

    def test_bad_acknowledgements_cannot_remap_or_clear_pending(self):
        source = self.create()
        sync_knowledge()
        source.name = "New"
        source.save(update_fields=["name"])
        correct = dict(knowledge_id=str(source.external_id), product_id=1, revision=2)
        for patch_item in ({"product_id": 2}, {"product_id": True}, {"revision": 1}, {"knowledge_id": str(uuid4())}):
            self.api.side_effect = lambda *args, item=patch_item: {"items": [correct | item]}
            self.assertEqual(sync_knowledge(), {"sent": 0, "pending": 1})
            self.assertEqual(KnowledgeEntry.objects.get().odoo_id, 1)
        self.api.side_effect = self.ack
        self.assertEqual(sync_knowledge(), {"sent": 1, "pending": 0})

    def test_permission_failure_does_not_multiply_requests(self):
        self.create()
        self.create()
        self.api.side_effect = OdooError("Access denied", http_status=403)
        with self.assertRaisesRegex(CommandError, "Access denied"):
            call_command("sync_odoo_knowledge")
        self.api.assert_called_once()
        self.assertEqual(KnowledgeEntry.objects.filter(failed_at__isnull=False).count(), 2)

    def test_transport_failure_stops_and_retry_isolates_rejected_item(self):
        self.create()
        rejected = self.create()
        self.create()
        self.api.side_effect = OdooConnectionError("Offline")
        with self.assertRaises(OdooConnectionError):
            sync_knowledge()
        self.api.assert_called_once()

        def reject(endpoint, data):
            if any(item["knowledge_id"] == str(rejected.external_id) for item in data["items"]):
                raise OdooError("Odoo has an incompatible product", http_status=400)
            return self.ack(endpoint, data)

        self.api.side_effect = reject
        self.assertEqual(sync_knowledge(), {"sent": 2, "pending": 1})
        pending = KnowledgeEntry.objects.get(sent_at=None)
        self.assertEqual(pending.source_id, rejected.external_id)
        self.assertEqual(pending.revision, 1)
        self.assertIsNotNone(pending.failed_at)
        self.api.side_effect = self.ack
        self.assertEqual(sync_knowledge(), {"sent": 1, "pending": 0})
