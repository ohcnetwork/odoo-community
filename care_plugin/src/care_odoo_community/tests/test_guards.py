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

from care_odoo_community.connector.connector import OdooConnectionError, OdooConnector, OdooError
from care_odoo_community.inventory.sync import flush_moves, reconcile
from care_odoo_community.inventory.tasks import send_stock_moves
from care_odoo_community.management.commands.check_odoo_sync import inspect_sync
from care_odoo_community.models import OdooStock, OdooStore, StockMove
from care_odoo_community.settings import plugin_settings


class GuardTests(TestCase):
    def setUp(self):
        for flag in ("BILLING_SYNC", "HR_SYNC", "INVENTORY_SYNC", "CATALOG_SYNC"):
            switch = patch.object(plugin_settings, f"CARE_ODOO_{flag}", flag == "INVENTORY_SYNC")
            switch.start()
            self.addCleanup(switch.stop)
        self.api = self.enterContext(patch.object(OdooConnector, "call_api", side_effect=self.confirm))
        self.enterContext(patch.object(plugin_settings, "CARE_ODOO_REQUIRE_PRESCRIPTION", False))
        self.enterContext(patch.object(plugin_settings, "CARE_ODOO_SEPARATE_TRANSFER_STAFF", False))
        self.reservations = []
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

    def confirm(self, endpoint, data):
        self.assertEqual(endpoint, "api/care/inventory/reserve")
        move_id = len(self.reservations) + 42
        self.reservations.append({**data, "move_id": move_id})
        return {"event_id": data["event_id"], "move_id": move_id, "state": "assigned", "available": "20"}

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
        hold = StockMove.objects.get()
        self.assertEqual(hold.action, "reserve")
        self.assertEqual(hold.reserved_move_id, 42)
        self.assertIsNotNone(hold.sent_at)
        self.assertEqual(hold.stock.revision, 1)
        self.api.assert_called_once_with(
            "api/care/inventory/reserve",
            {
                "event_id": f"{delivery.external_id}:transfer",
                "order_id": str(delivery.order.external_id),
                "facility_id": str(self.facility.external_id),
                "location_id": str(self.origin.external_id),
                "destination_id": str(self.destination.external_id),
                "product_id": str(self.product.external_id),
                "quantity": "4",
            },
        )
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
        self.assertEqual(event.destination.revision, 2)
        self.assertEqual(event.action, "transfer")
        self.assertEqual(event.pk, hold.pk)
        self.assertEqual(event.reserved_move_id, 42)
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
        self.assertEqual(self.balances(), [16, 0])
        release = StockMove.objects.get()
        self.assertEqual(release.action, "release")
        self.assertIsNone(release.sent_at)
        self.reservations.clear()
        self.api.side_effect = [
            {"event_id": release.event_id, "move_id": 42, "state": "assigned"},
            {"event_id": release.event_id, "move_id": 99, "state": "cancel"},
            {"event_id": release.event_id, "move_id": 42, "state": "cancel"},
            self.snapshot(20, 0),
        ]
        for _ in range(2):
            self.assertEqual(flush_moves(), 0)
            self.assertEqual(self.balances(), [16, 0])
        self.assertEqual(flush_moves(self.stock.pk), 1)
        self.assertEqual(self.api.call_args.args[0], "api/care/inventory/release")
        self.assertEqual(self.api.call_args.args[1]["event_id"], f"{delivery.external_id}:transfer")
        self.assertEqual(self.balances(), [16, 0])
        reconcile()
        self.assertEqual(self.balances(), [20, 0])
        with self.assertRaises(ValidationError), transaction.atomic():
            SupplyDelivery.objects.filter(pk=delivery.pk).delete()

    def test_unsaved_order_edits_cannot_redirect_a_transfer(self):
        delivery = self.dispatch()
        delivery.order.destination = self.native
        delivery.status = "completed"
        delivery.save(update_fields=["modified_date"])
        self.assertEqual(StockMove.objects.get().action, "reserve")
        delivery.order.destination = self.native
        delivery.save(update_fields=["status"])
        self.assertEqual(StockMove.objects.get().destination.item.location, self.destination)
        self.assertEqual(self.balances(), [16, 0])

    def snapshot(self, source, destination):
        return {
            "reservations": list(self.reservations),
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
            ],
        }

    def test_transfer_snapshot_excludes_both_sides_until_acknowledged(self):
        delivery = self.dispatch()
        api = self.api
        api.side_effect = None
        api.return_value = self.snapshot(16, 0)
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
        api.side_effect = [
            {"event_id": payload["event_id"], "move_id": 777},
            {"event_id": payload["event_id"], "move_id": 42},
        ]
        self.assertEqual(flush_moves(), 0)
        self.assertEqual(flush_moves(), 1)
        self.reservations.clear()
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

    def test_health_check_detects_older_addon_and_unverified_reservations(self):
        self.dispatch()
        self.api.side_effect = None
        self.api.return_value = {
            "protocol": 1,
            "links": True,
            "mapped_batches": 1,
            "capabilities": {"inventory": True, "automatic_inventory": True},
        }
        self.assertIn("immediate transfer reservations", str(inspect_sync()["issues"]))
        self.api.return_value["capabilities"]["transfer_reservations"] = True
        self.assertIn("immediate dispensing reservations", str(inspect_sync()["issues"]))
        self.api.return_value["capabilities"]["dispense_reservations"] = True
        self.assertEqual(inspect_sync()["issues"], [])
        OdooStock.objects.filter(pk=self.stock.pk).update(synced_at=None)
        self.assertIn("missing or inconsistent Odoo reservations", str(inspect_sync()["issues"]))

    def test_missing_reservation_blocks_issue_and_cannot_create_stock_on_cancellation(self):
        delivery = self.dispatch()
        self.reservations.clear()
        self.api.side_effect = None
        self.api.return_value = self.snapshot(20, 0)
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
        self.assertEqual(StockMove.objects.get().action, "reserve")

    def test_rollback_restores_hold_and_discards_transfer(self):
        with patch.object(send_stock_moves, "delay") as send, self.captureOnCommitCallbacks(execute=True):
            with transaction.atomic():
                self.receive(self.dispatch())
                transaction.set_rollback(True)
            send.assert_not_called()
        self.assertFalse(StockMove.objects.exists())
        self.assertEqual(self.balances(), [20])

    def test_reservation_must_be_confirmed_before_dispatch(self):
        def invalid(**changes):
            return lambda _, data: {
                "event_id": data["event_id"],
                "state": "assigned",
                "move_id": 42,
                "available": "16",
                **changes,
            }

        for response in (
            OdooConnectionError("offline"),
            OdooError("short"),
            invalid(move_id=True),
            invalid(state="partially_available"),
            invalid(event_id="wrong"),
            invalid(available="-1"),
        ):
            with self.subTest(response=response):
                self.api.side_effect = response
                with self.assertRaises(OdooError), transaction.atomic():
                    self.dispatch()
                self.assertFalse(SupplyDelivery.objects.exists())
                self.assertFalse(StockMove.objects.exists())
                self.assertEqual(self.balances(), [20])
        self.api.side_effect = invalid(available="7.5")
        self.dispatch()
        self.assertEqual(self.balances(), [7, 0])

    def test_pending_issue_cannot_be_overtaken_by_reservation(self):
        token = uuid4()
        StockMove.objects.create(stock=self.stock, action="dispense", source_id=token, dispense_id=token, quantity=1)
        with self.assertRaisesMessage(ValidationError, "earlier withdrawals"):
            self.dispatch()
        self.api.assert_not_called()

    def test_multiple_reservations_and_all_units_held(self):
        first = self.dispatch(5)
        self.item.refresh_from_db()
        self.dispatch(15)
        self.assertEqual(self.balances(), [0, 0])
        self.api.side_effect = None
        self.api.return_value = self.snapshot(0, 0)
        reconcile()
        self.assertIsNotNone(OdooStock.objects.get(pk=self.stock.pk).synced_at)
        self.assertEqual(self.balances(), [0, 0])
        self.receive(first)
        self.assertEqual(StockMove.objects.get(source_id=first.external_id).action, "transfer")

    def test_older_snapshot_cannot_overwrite_dispatch(self):
        def snapshot_during_dispatch(endpoint, data):
            snapshot = self.snapshot(20, 0)
            self.api.side_effect = self.confirm
            self.dispatch()
            return snapshot

        self.api.side_effect = snapshot_during_dispatch
        self.assertEqual(reconcile()["refreshed"], 0)
        self.assertEqual(self.balances(), [16, 0])
        self.assertEqual(StockMove.objects.get().action, "reserve")

    def test_tampered_reservation_cannot_reenable_stock(self):
        self.dispatch()
        original = self.reservations[0]
        self.api.side_effect = None
        for changes in ({"move_id": 321}, {"quantity": "3"}, {"order_id": str(uuid4())}):
            self.reservations = [{**original, **changes}]
            self.api.return_value = self.snapshot(17, 0)
            reconcile()
            self.assertEqual(self.balances(), [0, 0])
            self.assertEqual(StockMove.objects.get().action, "reserve")
        self.reservations = [original, original]
        self.api.return_value = self.snapshot(16, 0)
        with self.assertRaisesMessage(OdooError, "Duplicate"):
            reconcile()
        self.reservations = [original]
        self.api.return_value = self.snapshot(16, 0)
        reconcile()
        self.assertEqual(self.balances(), [16, 0])

    def test_remote_success_with_local_rollback_releases_only_the_orphan(self):
        with transaction.atomic():
            rolled_back = self.dispatch()
            transaction.set_rollback(True)
        self.assertFalse(SupplyDelivery.objects.exists())
        self.assertFalse(StockMove.objects.exists())
        self.api.side_effect = None
        self.api.return_value = self.snapshot(16, 0)
        with patch.object(send_stock_moves, "delay") as send, self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(reconcile()["pending"], 1)
        send.assert_called_once_with(self.stock.pk)
        release = StockMove.objects.get()
        self.assertEqual(release.action, "release")
        self.assertEqual(release.source_id, rolled_back.external_id)
        self.assertEqual(self.balances(), [16, 0])
        self.api.side_effect = [OdooError("busy"), self.snapshot(16, 0)]
        self.assertEqual(reconcile()["pending"], 1)
        self.assertEqual(StockMove.objects.count(), 1)
        self.reservations.clear()
        self.api.side_effect = [{"event_id": release.event_id, "move_id": 42, "state": "cancel"}, self.snapshot(20, 0)]
        self.assertEqual(reconcile()["pending"], 0)
        self.assertEqual(self.balances(), [20, 0])

    def test_store_status_requires_local_access_and_never_returns_patient_data(self):
        url = "/api/care_odoo_community/inventory/status/"
        client = APIClient()
        params = {"location_id": str(self.origin.external_id)}
        self.assertIn(client.get(url, params).status_code, (401, 403))
        client.force_authenticate(user=baker.make("users.User", is_superuser=False))
        self.assertEqual(client.get(url, params).status_code, 403)
        client.force_authenticate(user=self.user)
        self.assertEqual(client.get(url, {"location_id": "bad"}).status_code, 400)
        response = client.get(url, params)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertTrue(response.data["active"])
        self.assertFalse(response.data["stale"])
        self.assertEqual(response.data["pending_order_ids"], [])
        self.assertNotIn("patient", str(response.data))
        OdooStock.objects.update(synced_at=timezone.now() - timedelta(hours=2))
        self.assertTrue(client.get(url, params).data["stale"])
        self.assertFalse(client.get(url, {"location_id": str(self.native.external_id)}).data["active"])
        self.api.assert_not_called()

    def test_receipt_status_survives_failed_refresh_after_move_ack(self):
        delivery = self.dispatch()
        self.receive(delivery)
        client = APIClient()
        client.force_authenticate(user=self.user)

        def status():
            return client.get(
                "/api/care_odoo_community/inventory/status/", {"location_id": str(self.destination.external_id)}
            ).json()

        self.assertEqual(status()["pending_order_ids"], [str(delivery.order.external_id)])
        event = StockMove.objects.get()
        self.api.side_effect = [
            {"event_id": event.event_id, "move_id": 42, "state": "done"},
            OdooConnectionError("offline"),
        ]
        with self.assertRaises(OdooConnectionError):
            send_stock_moves(self.stock.pk)
        self.assertEqual(self.balances(), [16, 0])
        self.assertEqual(status()["pending"], 1)
        self.assertIsNotNone(StockMove.objects.get().sent_at)
        self.reservations.clear()
        self.api.side_effect = [self.snapshot(16, 4)]
        self.assertEqual(reconcile()["sent"], 0)
        self.assertEqual(self.balances(), [16, 4])
        self.assertEqual(status()["pending_order_ids"], [])
