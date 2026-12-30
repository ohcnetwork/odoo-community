import os
from io import StringIO
from unittest import skipUnless
from unittest.mock import patch

from care.emr.models.charge_item_definition import ChargeItemDefinition
from care.emr.models.resource_category import ResourceCategory
from django.core.management import call_command
from django.db import transaction
from django.test import TestCase
from model_bakery import baker

from care_odoo_community.catalog import SERVICE_CATEGORY, flush_catalog, send_catalog
from care_odoo_community.connector.connector import OdooConnectionError, OdooConnector
from care_odoo_community.models import CatalogEntry
from care_odoo_community.settings import plugin_settings


class CatalogTests(TestCase):
    def setUp(self):
        super().setUp()
        self.facility = baker.make("facility.Facility", created_by=baker.make("users.User"))
        enabled = patch.object(plugin_settings, "CARE_ODOO_CATALOG_SYNC", True)
        enabled.start()
        self.addCleanup(enabled.stop)
        api = patch.object(OdooConnector, "call_api", side_effect=self.ack)
        self.api = api.start()
        self.addCleanup(api.stop)

    @staticmethod
    def ack(endpoint, data):
        return {endpoint.split("/")[-1]: {"id": 42, "x_care_id": data["x_care_id"]}}

    def category(self, name="Tests", parent=None, kind=SERVICE_CATEGORY):
        return ResourceCategory.objects.create(
            title=name,
            slug=f"f-{self.facility.external_id}-{name}",
            resource_type=kind,
            facility=self.facility,
            parent=parent,
        )

    def service(self, category=None):
        return ChargeItemDefinition.objects.create(
            facility=self.facility,
            title="Visit",
            slug=f"f-{self.facility.external_id}-visit",
            status="active",
            category=category,
            price_components=[
                {"monetary_component_type": "base", "amount": "150.25"},
                {"monetary_component_type": "tax", "code": {"code": "gst", "display": "GST"}, "factor": "5"},
            ],
        )

    def test_disabled_and_unrelated_categories_skip_delivery(self):
        with patch.object(plugin_settings, "CARE_ODOO_CATALOG_SYNC", False):
            self.service(self.category())
            self.assertIsNone(send_catalog())
        self.category("Stock", kind="product_knowledge")
        self.category("Activities", kind="activity_definition")
        self.assertFalse(CatalogEntry.objects.exists())
        self.api.assert_not_called()

    @patch.object(send_catalog, "delay")
    def test_on_commit_dispatch_and_rollback(self, delay):
        with self.captureOnCommitCallbacks(execute=True):
            with transaction.atomic():
                self.service()
                transaction.set_rollback(True)
        self.assertFalse(CatalogEntry.objects.exists())
        delay.assert_not_called()
        with self.captureOnCommitCallbacks(execute=True):
            self.service()
            delay.assert_not_called()
        delay.assert_called_once_with(CatalogEntry.objects.get().pk)
        self.api.assert_not_called()

    def test_product_delivery_imports_missing_ancestors_in_order(self):
        with patch.object(plugin_settings, "CARE_ODOO_CATALOG_SYNC", False):
            root = self.category("Consultations")
            child = self.category("Visits", root)
        service = self.service(child)
        self.assertEqual(send_catalog(CatalogEntry.objects.get().pk), {"sent": 1, "pending": 0})
        self.assertEqual(
            [request.args[1]["x_care_id"] for request in self.api.call_args_list],
            [str(record.external_id) for record in [root, child, service]],
        )
        payload = self.api.call_args.args[1]
        self.assertEqual(payload["category"]["parent_x_care_id"], str(root.external_id))
        self.assertEqual(payload["mrp"], "150.25")
        self.assertEqual(payload["taxes"][0]["tax_code"], "gst")
        self.assertEqual(payload["slug"], service.slug)
        self.assertEqual(payload["facility_external_id"], str(self.facility.external_id))
        self.assertEqual(CatalogEntry.objects.filter(odoo_id=42).count(), 3)

    def test_coalescing_transport_failure_and_soft_delete(self):
        service = self.service()
        service.title = "Revised"
        service.save(update_fields=["title"])
        service.save(update_fields=["tags"])
        self.assertEqual(CatalogEntry.objects.get().revision, 2)
        self.api.side_effect = OdooConnectionError("offline")
        self.assertEqual(flush_catalog(), {"sent": 0, "pending": 1})
        self.assertIsNotNone(CatalogEntry.objects.get().failed_at)
        self.api.side_effect = self.ack
        self.assertEqual(flush_catalog(), {"sent": 1, "pending": 0})
        self.assertEqual(self.api.call_args.args[1]["product_name"], "Revised")
        self.assertIsNone(CatalogEntry.objects.get().failed_at)
        service.delete()
        flush_catalog()
        self.assertEqual(self.api.call_args.args[1]["status"], "retired")
        self.assertEqual(self.api.call_args.args[1]["source_revision"], 3)

    def test_inflight_acknowledgement_cannot_drop_a_newer_revision(self):
        service = self.service()

        def concurrent_edit(endpoint, data):
            service.status = "draft"
            service.save(update_fields=["status"])
            return self.ack(endpoint, data)

        self.api.side_effect = concurrent_edit
        self.assertEqual(flush_catalog(), {"sent": 0, "pending": 1})
        self.api.side_effect = self.ack
        self.assertEqual(flush_catalog(), {"sent": 1, "pending": 0})
        self.assertEqual(self.api.call_args.args[1]["status"], "draft")

    def test_unrelated_and_cross_facility_categories_are_not_imported(self):
        category = self.category(kind="product_knowledge")
        service = self.service(category)
        self.assertEqual(flush_catalog()["pending"], 1)
        category.resource_type = SERVICE_CATEGORY
        category.facility = baker.make("facility.Facility", created_by=self.facility.created_by)
        with patch.object(plugin_settings, "CARE_ODOO_CATALOG_SYNC", False):
            category.save()
        self.assertEqual(flush_catalog()["pending"], 1)
        self.api.assert_not_called()
        service.status = "retired"
        service.save(update_fields=["status"])
        self.assertEqual(flush_catalog(), {"sent": 1, "pending": 0})
        self.assertEqual(self.api.call_args.args[1]["category"]["x_care_id"], "uncategorized")

    def test_bad_acknowledgement_and_category_retirement(self):
        category = self.category()
        self.api.side_effect = None
        self.api.return_value = {"category": {"id": 1, "x_care_id": "different"}}
        self.assertEqual(flush_catalog()["pending"], 1)
        category.delete()
        self.api.side_effect = self.ack
        self.assertEqual(flush_catalog()["pending"], 0)
        self.assertTrue(self.api.call_args.args[1]["retired"])

    def test_explicit_backfill_uses_same_identity_and_excludes_other_categories(self):
        with patch.object(plugin_settings, "CARE_ODOO_CATALOG_SYNC", False):
            self.category(kind="product_knowledge")
            self.service(self.category("Visits"))
            call_command("sync_to_odoo", "categories", dry_run=True, stdout=StringIO())
            self.assertFalse(CatalogEntry.objects.exists())
            call_command("sync_to_odoo", "categories", stdout=StringIO())
            call_command("sync_to_odoo", "products", stdout=StringIO())
            self.assertEqual(self.api.call_count, 2)
            self.assertEqual(CatalogEntry.objects.filter(sent_at__isnull=False).count(), 2)

    def test_invalid_price_isolated_and_withdrawal_can_still_complete(self):
        service = self.service()
        service.price_components = [None]
        service.save(update_fields=["price_components"])
        self.category("Another")
        self.assertEqual(flush_catalog(), {"sent": 1, "pending": 1})
        self.assertEqual(self.api.call_args.args[0], "api/add/category")
        service.delete()
        self.assertEqual(flush_catalog(), {"sent": 1, "pending": 0})
        self.assertEqual(self.api.call_args.args[1]["status"], "retired")
        self.assertFalse(self.api.call_args.args[1].get("slug"))

    def test_hard_delete_keeps_identity_until_archival_is_acknowledged(self):
        service = self.service()
        flush_catalog()
        ChargeItemDefinition.objects.filter(pk=service.pk).delete()
        self.assertEqual(CatalogEntry.objects.get().retired_title, "Visit")
        self.assertEqual(flush_catalog(), {"sent": 1, "pending": 0})
        payload = self.api.call_args.args[1]
        self.assertEqual(payload["x_care_id"], str(service.external_id))
        self.assertEqual(payload["status"], "retired")
        self.assertFalse(CatalogEntry.objects.get().retired_title)

    def test_conditional_tax_is_not_flattened_to_a_default_sales_tax(self):
        service = self.service()
        service.price_components[1]["conditions"] = [{"example": True}]
        service.save(update_fields=["price_components"])
        self.assertEqual(flush_catalog(), {"sent": 0, "pending": 1})
        self.api.assert_not_called()


@skipUnless(os.environ.get("CARE_ODOO_BILLING_E2E") == "1", "Requires disposable Odoo billing database")
class LiveCatalogTests(TestCase):
    def test_category_and_service_update_retire_and_reactivate(self):
        self.assertEqual(plugin_settings.CARE_ODOO_DATABASE, "carebilling")
        self.assertIn(plugin_settings.CARE_ODOO_HOST, {"127.0.0.1", "localhost"})
        with patch.object(plugin_settings, "CARE_ODOO_CATALOG_SYNC", True):
            facility = baker.make("facility.Facility", created_by=baker.make("users.User"))
            category = ResourceCategory.objects.create(
                title="Consultations",
                slug=f"f-{facility.external_id}-consultations",
                facility=facility,
                resource_type=SERVICE_CATEGORY,
            )
            service = ChargeItemDefinition.objects.create(
                facility=facility,
                category=category,
                title="Consultation",
                slug=f"f-{facility.external_id}-consultation",
                status="active",
                price_components=[{"monetary_component_type": "base", "amount": "125.00"}],
            )
            self.assertEqual(send_catalog(), {"sent": 2, "pending": 0})
            category_entry = CatalogEntry.objects.get(source_id=category.external_id)
            product_entry = CatalogEntry.objects.get(source_id=service.external_id)
            self.assertTrue(product_entry.odoo_id)
            self.assertTrue(category_entry.odoo_id)
            category.title = "Medical consultations"
            category.save(update_fields=["title"])
            service.price_components[0]["amount"] = "130.00"
            service.save(update_fields=["price_components"])
            self.assertEqual(send_catalog(), {"sent": 2, "pending": 0})
            self.assertEqual(CatalogEntry.objects.get(pk=category_entry.pk).odoo_id, category_entry.odoo_id)
            for status in ("retired", "active"):
                service.status = status
                service.save(update_fields=["status"])
                self.assertEqual(send_catalog(), {"sent": 1, "pending": 0})
                self.assertEqual(CatalogEntry.objects.get(pk=product_entry.pk).odoo_id, product_entry.odoo_id)
