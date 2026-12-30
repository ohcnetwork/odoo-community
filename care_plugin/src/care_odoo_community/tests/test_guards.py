"""Exercise CARE's native stock writers with linked, empty, legacy and unmanaged stores."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from care.emr.api.viewsets.inventory.supply_delivery import SupplyDeliveryViewSet
from care.emr.models.inventory_item import InventoryItem
from care.emr.models.location import FacilityLocation
from care.emr.models.medication_dispense import MedicationDispense
from care.emr.models.product import Product
from care.emr.models.supply_delivery import DeliveryOrder, SupplyDelivery
from care.emr.resources.inventory.inventory_item.sync_inventory_item import sync_inventory_item
from care.emr.resources.inventory.supply_delivery.cancel_delivery_order import cancel_supply_deliveries
from django.db import transaction
from django.test import TestCase
from django.utils import timezone
from model_bakery import baker
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient

from care_odoo_community.connector.connector import OdooConnector, OdooError
from care_odoo_community.inventory.sync import flush_moves, reconcile
from care_odoo_community.inventory.tasks import send_stock_moves
from care_odoo_community.models import OdooStock, OdooStore, StockMove
from care_odoo_community.settings import plugin_settings


class GuardTests(TestCase):
    def setUp(self):
        for flag in ("BILLING_SYNC", "HR_SYNC", "INVENTORY_SYNC", "CATALOG_SYNC"):
            switch = patch.object(plugin_settings, f"CARE_ODOO_{flag}", flag == "INVENTORY_SYNC")
            switch.start()
            self.addCleanup(switch.stop)
        self.user = baker.make("users.User", is_superuser=True)
        self.facility = baker.make("facility.Facility", created_by=self.user)
        self.origin, self.destination, self.native = baker.make(
            FacilityLocation, facility=self.facility, status="active", inventory_usage="store", _quantity=3
        )
        self.knowledge = baker.make(
            "emr.ProductKnowledge",
            facility=self.facility,
            status="active",
            name="Oral rehydration salts",
            slug=f"f-{self.facility.external_id}-salts",
            product_type="medication",
            base_unit={"system": "http://unitsofmeasure.org", "code": "{sachet}", "display": "Sachet"},
        )
        self.product = baker.make(
            Product,
            facility=self.facility,
            product_knowledge=self.knowledge,
            status="active",
            standard_pack_size=10,
            batch={"lot_number": "LOT-1"},
            expiration_date=timezone.now() + timedelta(days=60),
        )
        self.item = baker.make(
            InventoryItem, location=self.origin, product=self.product, status="active", net_content=20
        )
        self.stock = OdooStock.objects.create(item=self.item, synced_at=timezone.now())
        OdooStore.objects.create(location=self.origin, odoo_location_id=1)
        OdooStore.objects.create(location=self.destination, odoo_location_id=2)
        self.view = SupplyDeliveryViewSet()
        self.view.request = SimpleNamespace(user=self.user, data={})

    def assert_blocked(self, record, **changes):
        for field, value in changes.items():
            with self.subTest(field=field):
                setattr(record, field, value)
                with self.assertRaises(ValidationError), transaction.atomic():
                    record.save(update_fields=[field])
                record.refresh_from_db()

    def test_empty_store_prevents_receipts_and_location_changes(self):
        for model in ("emr.DeliveryOrder", "emr.RequestOrder"):
            with self.assertRaisesMessage(ValidationError, "in Odoo"):
                baker.make(model, destination=self.destination)
        self.assert_blocked(
            self.destination,
            deleted=True,
            inventory_usage="supplier",
            status="inactive",
            external_id=uuid4(),
            parent=self.native,
            facility=baker.make("facility.Facility", created_by=self.user),
        )
        self.destination.name = "Pharmacy"
        self.destination.save(update_fields=["name"])
        self.assertFalse(InventoryItem.objects.filter(location=self.destination).exists())

    def test_native_product_upsert_cannot_add_a_batch(self):
        client = APIClient()
        client.force_authenticate(user=self.user)
        payload = {
            "product_knowledge": self.knowledge.slug,
            "batch": {"lot_number": "LOT-2"},
            "status": "active",
            "standard_pack_size": 10,
            "extensions": {},
        }
        response = client.post(
            f"/api/v1/facility/{self.facility.external_id}/product/upsert/",
            {"datapoints": [payload]},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("receive its batches in Odoo", str(response.data))
        self.assertEqual(Product.objects.count(), 1)

    def test_products_and_stock_keep_their_identity(self):
        with self.assertRaisesMessage(ValidationError, "receive its batches in Odoo"):
            baker.make(Product, facility=self.facility, product_knowledge=self.knowledge)
        alternate = baker.make("emr.ProductKnowledge", facility=self.facility)
        self.assert_blocked(
            self.product,
            product_knowledge=alternate,
            status="inactive",
            standard_pack_size=2,
            deleted=True,
            external_id=uuid4(),
            batch={"lot_number": "other"},
            expiration_date=timezone.now(),
            purchase_price=8,
        )
        self.product.charge_item_definition = baker.make("emr.ChargeItemDefinition", facility=self.facility)
        self.product.save(update_fields=["charge_item_definition"])
        self.assert_blocked(
            self.item, net_content=45, location=self.native, status="inactive", external_id=uuid4(), deleted=True
        )
        with self.assertRaisesMessage(ValidationError, "Only Odoo"):
            baker.make(InventoryItem, location=self.destination, product=self.product, status="active", net_content=12)
        sync_inventory_item(inventory_item=self.item)
        self.assertEqual(self.item.net_content, 20)

    def test_legacy_store_does_not_lock_unrelated_product_authoring(self):
        OdooStore.objects.all().delete()
        baker.make(Product, facility=self.facility, product_knowledge=self.knowledge)
        with self.assertRaises(ValidationError):
            baker.make(DeliveryOrder, destination=self.origin)
        self.assert_blocked(self.origin, status="inactive")
        self.assert_blocked(self.product, standard_pack_size=1)
        self.assert_blocked(self.item, net_content=1)

    def test_native_receipts_still_work(self):
        order = baker.make(DeliveryOrder, destination=self.native, status="in_progress")
        delivery = SupplyDelivery(
            order=order,
            supplied_item=self.product,
            supplied_item_quantity=4,
            status="completed",
            supplied_item_condition="normal",
            delivery_type="product",
        )
        self.view.perform_create(delivery)
        self.assertEqual(InventoryItem.objects.get(location=self.native).net_content, 4)
        self.assertEqual(StockMove.objects.count(), 0)
        self.assert_blocked(order, destination=self.destination)

    def test_inactive_knowledge_blocks_dispensing(self):
        self.knowledge.status = "retired"
        self.knowledge.save(update_fields=["status"])
        patient = baker.make("emr.Patient")
        encounter = baker.make("emr.Encounter", patient=patient, facility=self.facility)
        with self.assertRaisesMessage(ValidationError, "unavailable"):
            MedicationDispense.objects.create(
                patient=patient,
                encounter=encounter,
                item=self.item,
                location=self.origin,
                quantity=1,
                status="completed",
            )
        self.assertFalse(StockMove.objects.exists())

    def test_unsaved_status_cannot_reverse_a_dispense_or_return(self):
        patient = baker.make("emr.Patient")
        dispense = MedicationDispense.objects.create(
            patient=patient,
            encounter=baker.make("emr.Encounter", patient=patient, facility=self.facility),
            item=self.item,
            location=self.origin,
            quantity=4,
            status="completed",
        )
        dispense.status = "cancelled"
        dispense.save(update_fields=["deleted"])
        self.assertEqual(self.balances(), [16])
        order = baker.make(DeliveryOrder, destination=self.origin, patient=patient, status="in_progress")
        delivery = SupplyDelivery(
            order=order,
            supplied_item=self.product,
            supplied_item_quantity=1,
            status="completed",
            supplied_item_condition="normal",
            delivery_type="product",
        )
        self.view.perform_create(delivery)
        delivery.status = "abandoned"
        delivery.save(update_fields=["deleted"])
        self.assertEqual(self.balances(), [17])
        self.assertEqual(
            list(StockMove.objects.order_by("pk").values_list("action", flat=True)), ["dispense", "return"]
        )

    def dispatch(self, quantity=4, **kwargs):
        order = baker.make(DeliveryOrder, origin=self.origin, destination=self.destination, status="in_progress")
        delivery = SupplyDelivery(
            order=order,
            supplied_inventory_item=self.item,
            supplied_item_quantity=quantity,
            supplied_item_condition="normal",
            delivery_type="product",
            **kwargs,
        )
        self.view.perform_create(delivery)
        return delivery

    def receive(self, delivery):
        delivery.status = "completed"
        self.view.perform_update(delivery)

    def balances(self):
        return list(InventoryItem.objects.order_by("pk").values_list("net_content", flat=True))

    def test_transfer_holds_then_delivers_and_reverses_once(self):
        order = baker.make("emr.RequestOrder", origin=self.origin, destination=self.destination, status="in_progress")
        request = baker.make("emr.SupplyRequest", order=order, item=self.knowledge, quantity=4)
        delivery = self.dispatch("4", supply_request=request)
        self.assertEqual(self.balances(), [16, 0])
        self.assertFalse(StockMove.objects.exists())
        self.assertEqual(OdooStock.objects.get().revision, 1)
        with patch.object(send_stock_moves, "delay") as send, self.captureOnCommitCallbacks(execute=True):
            self.receive(delivery)
            self.receive(delivery)
            send.assert_not_called()
        send.assert_called_once_with(self.stock.pk)
        self.assertEqual(self.balances(), [16, 0])
        event = StockMove.objects.get()
        self.assertEqual(event.event_id, f"{delivery.external_id}:transfer")
        self.assertEqual(event.order_id, delivery.order.external_id)
        self.assertIsNone(event.dispense_id)
        self.assertEqual(event.destination.item.location, self.destination)
        self.assertEqual(event.stock.revision, 2)
        self.assertEqual(event.destination.revision, 1)
        self.assertIsNone(event.destination.synced_at)
        with self.assertRaises(ValidationError):
            cancel_supply_deliveries(delivery.order, "entered_in_error", self.user)
        # Simulate the acknowledged Odoo snapshot. The reversal must not credit the source.
        StockMove.objects.update(sent_at=timezone.now())
        OdooStock.objects.update(synced_at=timezone.now())
        InventoryItem.objects.filter(pk=event.destination_id).update(net_content=4)
        cancel_supply_deliveries(delivery.order, "entered_in_error", self.user)
        self.assertEqual(self.balances(), [16, 0])
        self.assertEqual(StockMove.objects.last().event_id, f"{delivery.external_id}:cancel_transfer")
        self.assertEqual(StockMove.objects.count(), 2)

    def test_cancel_in_progress_releases_only_the_original_hold(self):
        delivery = self.dispatch()
        self.assert_blocked(delivery, supplied_item_quantity=3, external_id=uuid4(), deleted=True)
        self.assert_blocked(
            delivery.order, origin=self.native, destination=self.native, patient=baker.make("emr.Patient")
        )
        cancel_supply_deliveries(delivery.order, "abandoned", self.user)
        self.assertEqual(self.balances(), [20, 0])
        self.assertFalse(StockMove.objects.exists())
        with self.assertRaises(ValidationError), transaction.atomic():
            SupplyDelivery.objects.filter(pk=delivery.pk).delete()

    def test_unsaved_order_edits_cannot_redirect_a_transfer(self):
        delivery = self.dispatch()
        delivery.order.destination = self.native
        delivery.status = "completed"
        delivery.save(update_fields=["modified_date"])
        self.assertFalse(StockMove.objects.exists())
        delivery.order.destination = self.native
        delivery.save(update_fields=["status"])
        self.assertEqual(StockMove.objects.get().destination.item.location, self.destination)
        self.assertEqual(self.balances(), [16, 0])

    def snapshot(self, source, destination):
        return {
            "items": [
                {
                    "location_id": str(store.external_id),
                    "facility_id": str(self.facility.external_id),
                    "product_id": str(self.product.external_id),
                    "lot_number": "LOT-1",
                    "expiration_date": self.product.expiration_date.isoformat(),
                    "quantity": str(quantity),
                }
                for store, quantity in ((self.origin, source), (self.destination, destination))
            ]
        }

    @patch.object(OdooConnector, "call_api")
    def test_transfer_snapshot_excludes_both_sides_until_acknowledged(self, api):
        delivery = self.dispatch()
        api.return_value = self.snapshot(20, 0)
        reconcile()
        self.assertEqual(self.balances(), [16, 0])
        self.receive(delivery)
        api.side_effect = [OdooError("offline"), self.snapshot(25, 4)]
        self.assertEqual(reconcile(), {"sent": 0, "refreshed": 0, "pending": 1})
        payload = api.call_args_list[-2].args[1]
        self.assertEqual(payload["event_id"], f"{delivery.external_id}:transfer")
        self.assertEqual(payload["order_id"], str(delivery.order.external_id))
        self.assertEqual(payload["destination_id"], str(self.destination.external_id))
        self.assertNotIn("dispense_id", payload)
        self.assertEqual(self.balances(), [16, 0])
        with self.assertRaisesMessage(ValidationError, "failed Odoo"):
            self.dispatch(1)
        api.side_effect = [{"event_id": payload["event_id"]}]
        self.assertEqual(flush_moves(), 1)
        self.assertEqual(api.call_args.args[1], payload)
        self.assertEqual(self.balances(), [16, 0])
        delivery.status = "entered_in_error"
        with self.assertRaisesMessage(ValidationError, "refresh the receiving store"):
            delivery.save(update_fields=["status"])
        api.side_effect = None
        api.return_value = self.snapshot(16, 4)
        reconcile()
        self.assertEqual(self.balances(), [16, 4])
        cancel_supply_deliveries(delivery.order, "entered_in_error", self.user)
        self.assertEqual(self.balances(), [16, 0])
        api.side_effect = [{"event_id": f"{delivery.external_id}:cancel_transfer"}, self.snapshot(20, 0)]
        self.assertEqual(reconcile()["sent"], 1)
        self.assertEqual(self.balances(), [20, 0])

    @patch.object(OdooConnector, "call_api")
    def test_short_snapshot_cannot_create_stock_on_cancellation(self, api):
        delivery = self.dispatch()
        api.return_value = self.snapshot(3, 0)
        reconcile()
        self.assertIsNone(OdooStock.objects.get(pk=self.stock.pk).synced_at)
        with self.assertRaisesMessage(ValidationError, "unfulfilled transfer"):
            self.receive(delivery)
        cancel_supply_deliveries(delivery.order, "abandoned", self.user)
        self.assertEqual(self.balances(), [0, 0])

    def test_rejects_native_or_cross_facility_transfer(self):
        other = baker.make("facility.Facility", created_by=self.user)
        store = baker.make(FacilityLocation, facility=other, status="active", inventory_usage="store")
        OdooStore.objects.create(location=store, odoo_location_id=3)
        for origin, destination in (
            (self.origin, self.native),
            (self.native, self.destination),
            (self.origin, self.origin),
            (self.origin, store),
        ):
            with self.assertRaises(ValidationError):
                baker.make(DeliveryOrder, origin=origin, destination=destination)
        with self.assertRaises(ValidationError):
            baker.make(
                DeliveryOrder, origin=self.origin, destination=self.destination, patient=baker.make("emr.Patient")
            )

    def test_damaged_or_unavailable_stock_cannot_be_transferred(self):
        with self.assertRaises(ValidationError):
            self.dispatch(21)
        delivery = self.dispatch()
        delivery.supplied_item_condition = "damaged"
        with self.assertRaisesMessage(ValidationError, "damaged"):
            self.receive(delivery)
        self.assertEqual(self.balances(), [16, 0])
        self.assertFalse(StockMove.objects.exists())

    def test_rollback_restores_hold_and_discards_transfer(self):
        with patch.object(send_stock_moves, "delay") as send, self.captureOnCommitCallbacks(execute=True):
            with transaction.atomic():
                self.receive(self.dispatch())
                transaction.set_rollback(True)
            send.assert_not_called()
        self.assertFalse(StockMove.objects.exists())
        self.assertEqual(self.balances(), [20])
