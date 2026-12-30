from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4, uuid5

from care.emr.api.viewsets.inventory.dispense_order import cancel_dispense_order
from care.emr.api.viewsets.inventory.supply_delivery import SupplyDeliveryViewSet
from care.emr.api.viewsets.medication_dispense import MedicationDispenseViewSet
from care.emr.models.inventory_item import InventoryItem
from care.emr.models.medication_dispense import MedicationDispense
from care.emr.models.supply_delivery import SupplyDelivery
from care.emr.resources.inventory.inventory_item.sync_inventory_item import sync_inventory_item
from care.emr.resources.inventory.supply_delivery.cancel_delivery_order import cancel_supply_deliveries
from django.db import transaction
from django.test import TestCase
from django.utils import timezone
from model_bakery import baker
from rest_framework.exceptions import ValidationError

from care_odoo_community.connector.connector import OdooConnectionError, OdooConnector, OdooError
from care_odoo_community.inventory.sync import flush_moves, reconcile
from care_odoo_community.inventory.tasks import send_stock_moves
from care_odoo_community.models import OdooStock, StockMove
from care_odoo_community.settings import plugin_settings
from care_odoo_community.tests.stock_fakes import FakeReservations


class InventoryTests(TestCase):
    def setUp(self):
        for flag, value in (("INVENTORY_SYNC", True), ("BILLING_SYNC", False), ("HR_SYNC", False)):
            switch = patch.object(plugin_settings, f"CARE_ODOO_{flag}", value)
            switch.start()
            self.addCleanup(switch.stop)
        self.enterContext(patch.object(plugin_settings, "CARE_ODOO_REQUIRE_PRESCRIPTION", False))
        self.odoo = FakeReservations()
        api = patch.object(OdooConnector, "call_api", side_effect=self.odoo)
        self.api = api.start()
        self.addCleanup(api.stop)

        self.user = baker.make("users.User")
        self.facility = baker.make("facility.Facility", created_by=self.user)
        self.location = baker.make(
            "emr.FacilityLocation", facility=self.facility, status="active", inventory_usage="store"
        )
        self.patient = baker.make("emr.Patient")
        self.encounter = baker.make("emr.Encounter", patient=self.patient, facility=self.facility)
        knowledge = baker.make("emr.ProductKnowledge", facility=self.facility)
        self.product = baker.make(
            "emr.Product",
            facility=self.facility,
            product_knowledge=knowledge,
            status="active",
            batch={"lot_number": "L1"},
        )
        self.line = {
            "facility_id": str(self.facility.external_id),
            "location_id": str(self.location.external_id),
            "product_id": str(self.product.external_id),
            "quantity": "12.5",
            "lot_number": "L1",
            "expiration_date": (timezone.now() + timedelta(days=10)).isoformat(),
        }
        self.api.return_value = {"items": [self.line]}
        reconcile()
        self.item = InventoryItem.objects.get(location=self.location, product=self.product)
        self.api.reset_mock()

    def view(self, cls):
        view = cls()
        view.request = SimpleNamespace(user=self.user, data={})
        return view

    def dispense(self, quantity=2, order=None, status="completed"):
        instance = MedicationDispense(
            patient=self.patient,
            encounter=self.encounter,
            location=self.location,
            item=self.item,
            quantity=quantity,
            status=status,
            order=order,
        )
        instance._fully_dispensed = None
        self.view(MedicationDispenseViewSet).perform_create(instance)
        return instance

    def patient_return(self, quantity, patient=None):
        order = baker.make(
            "emr.DeliveryOrder", destination=self.location, patient=patient or self.patient, status="in_progress"
        )
        delivery = SupplyDelivery(
            order=order,
            supplied_item=self.product,
            supplied_item_quantity=quantity,
            status="completed",
            supplied_item_condition="normal",
            delivery_type="product",
        )
        self.view(SupplyDeliveryViewSet).perform_create(delivery)
        return delivery

    def assert_stock(self, expected):
        self.item.refresh_from_db()
        self.assertEqual(self.item.net_content, expected)
        sync_inventory_item(inventory_item=self.item)
        self.assertEqual(self.item.net_content, expected)

    def test_snapshot_updates_existing_item_and_zeros_removed_mapping(self):
        self.assert_stock(12)
        self.product.refresh_from_db()
        self.assertEqual(self.product.expiration_date.isoformat(), self.line["expiration_date"])
        self.line["quantity"] = "6"
        reconcile()
        reconcile()
        self.assert_stock(6)
        self.assertEqual(InventoryItem.objects.count(), 1)
        self.api.return_value = {"items": []}
        reconcile()
        self.assert_stock(0)
        self.assertIsNone(OdooStock.objects.get().synced_at)

    def test_rejects_malformed_or_cross_facility_snapshot_as_a_unit(self):
        for invalid in (
            {},
            {"items": [self.line, self.line]},
            {"items": [{**self.line, "facility_id": str(uuid4())}]},
            {"items": [{**self.line, "lot_number": "another"}]},
            {"items": [{**self.line, "quantity": "-1"}]},
        ):
            self.api.return_value = invalid
            with self.assertRaises(OdooError):
                reconcile()
            self.assert_stock(12)

    def test_only_issues_once_and_reverses_on_order_cancellation(self):
        order = baker.make(
            "emr.DispenseOrder",
            patient=self.patient,
            facility=self.facility,
            location=self.location,
            status="in_progress",
        )
        with patch.object(send_stock_moves, "delay") as delay, self.captureOnCommitCallbacks(execute=True):
            dispense = self.dispense(order=order, status="preparation")
            dispense.status = "completed"
            self.view(MedicationDispenseViewSet).perform_update(dispense)
            delay.assert_not_called()
        delay.assert_called_once_with(self.item.pk)
        self.assert_stock(10)
        order.status = "abandoned"
        cancel_dispense_order(order, self.user)
        self.assert_stock(12)
        self.assertEqual(
            list(StockMove.objects.order_by("pk").values_list("action", flat=True)), ["dispense", "cancel"]
        )

    def test_rollback_discards_stock_move_and_dispatch(self):
        with patch.object(send_stock_moves, "delay") as delay, self.captureOnCommitCallbacks(execute=True):
            with transaction.atomic():
                self.dispense()
                transaction.set_rollback(True)
        delay.assert_not_called()
        self.assertFalse(StockMove.objects.exists())
        self.assert_stock(12)

    def test_dispense_retry_keeps_event_and_blocks_later_moves_until_confirmation(self):
        dispense = self.dispense()
        self.dispense()
        self.api.reset_mock()
        self.api.side_effect = OdooConnectionError("offline")
        with self.assertRaises(OdooConnectionError):
            flush_moves()
        body = self.api.call_args.args[1]
        self.assertEqual(
            body,
            {
                "event_id": f"{dispense.external_id}:dispense",
                "dispense_id": str(dispense.external_id),
                "facility_id": self.line["facility_id"],
                "location_id": self.line["location_id"],
                "product_id": self.line["product_id"],
                "quantity": "2.000000",
            },
        )
        with self.assertRaisesMessage(ValidationError, "failed stock movements"):
            self.dispense()
        self.api.side_effect = None
        self.api.return_value = {"event_id": "wrong"}
        self.assertEqual(flush_moves(), 0)
        self.assertEqual(self.api.call_count, 2)
        self.assertEqual(self.api.call_args.args[1], body)
        self.assert_stock(8)
        self.api.reset_mock()
        self.api.side_effect = self.odoo
        self.assertEqual(flush_moves(), 2)
        self.assertEqual(flush_moves(), 0)
        self.assertFalse(StockMove.objects.filter(sent_at=None).exists())

    def test_older_snapshot_never_restores_dispensed_units(self):
        def dispense_during_read(endpoint, data, **kwargs):
            self.api.side_effect = self.odoo
            self.dispense()
            StockMove.objects.update(sent_at=timezone.now())
            return {"items": [self.line]}

        self.api.side_effect = dispense_during_read
        self.assertEqual(reconcile()["refreshed"], 0)
        self.assert_stock(10)

    def test_rejected_move_cannot_be_overwritten_by_snapshot(self):
        self.dispense()
        self.api.side_effect = [OdooError("stock mismatch"), {"items": [self.line]}]
        self.assertEqual(reconcile(), {"sent": 0, "refreshed": 0, "pending": 1})
        self.assert_stock(10)

    def test_partial_patient_return_spans_issues_and_reverses_exact_allocations(self):
        first = self.dispense()
        second = self.dispense(4)
        delivery = self.patient_return(5)
        self.assert_stock(11)
        refs = {
            str(uuid5(delivery.external_id, str(first.external_id))): Decimal(2),
            str(uuid5(delivery.external_id, str(second.external_id))): Decimal(3),
        }
        moves = StockMove.objects.filter(action="return")
        self.assertEqual({m.event_id: m.quantity for m in moves}, {f"{ref}:return": qty for ref, qty in refs.items()})
        with self.assertRaisesMessage(ValidationError, "patient returns"):
            second.status = "cancelled"
            self.view(MedicationDispenseViewSet).perform_update(second)
        cancel_supply_deliveries(delivery.order, "entered_in_error", self.user)
        self.assert_stock(6)
        moves = StockMove.objects.filter(action="cancel_return")
        self.assertEqual(
            {m.event_id: m.quantity for m in moves}, {f"{ref}:cancel_return": qty for ref, qty in refs.items()}
        )
        self.api.reset_mock()
        self.api.side_effect = self.odoo
        # One outbox read plus one acknowledgement per move, including split returns.
        with self.assertNumQueries(7):
            self.assertEqual(flush_moves(), 6)
        issues, returns = self.api.call_args_list[:2], self.api.call_args_list[2:]
        for call in issues:
            self.assertNotIn("return_order_id", call.args[1])
        for call in returns:
            payload = call.args[1]
            self.assertEqual(payload["return_order_id"], str(delivery.order.external_id))
            self.assertEqual(
                set(payload),
                {"event_id", "dispense_id", "return_order_id", "facility_id", "location_id", "product_id", "quantity"},
            )

    def test_rejects_return_from_another_patient_or_in_excess_of_dispenses(self):
        self.dispense()
        with self.assertRaisesMessage(ValidationError, "exceeds"):
            self.patient_return(1, baker.make("emr.Patient"))
        with self.assertRaisesMessage(ValidationError, "exceeds"):
            self.patient_return(3)
        self.assertEqual(StockMove.objects.count(), 1)
        self.assert_stock(10)

    def test_stale_or_expired_stock_is_not_dispensable(self):
        OdooStock.objects.update(synced_at=timezone.now() - timedelta(hours=2))
        with self.assertRaisesMessage(ValidationError, "Refresh stock"):
            self.dispense()
        self.line["expiration_date"] = (timezone.now() - timedelta(days=1)).isoformat()
        reconcile()
        self.assert_stock(0)
        with self.assertRaisesMessage(ValidationError, "enough stock"):
            self.dispense()
        self.assertFalse(StockMove.objects.exists())

    def test_managed_store_rejects_native_purchase_receipt_and_transfer(self):
        other = baker.make("emr.FacilityLocation", facility=self.facility)
        for order, kwargs in (
            ("RequestOrder", {"destination": self.location}),
            ("DeliveryOrder", {"destination": self.location}),
            ("DeliveryOrder", {"origin": self.location, "destination": other}),
        ):
            with self.assertRaisesMessage(ValidationError, "inventory team for purchases or receipts"):
                baker.make(f"emr.{order}", **kwargs)
        baker.make("emr.DeliveryOrder", destination=other)
        self.assert_stock(12)

    def test_rejects_adoption_of_native_inventory(self):
        location = baker.make("emr.FacilityLocation", facility=self.facility, status="active", inventory_usage="store")
        item = baker.make(InventoryItem, location=location, product=self.product, net_content=20)
        self.api.return_value = {"items": [{**self.line, "location_id": str(location.external_id)}]}
        with self.assertRaisesMessage(OdooError, "Reconcile native stock"):
            reconcile()
        item.refresh_from_db()
        self.assertEqual(item.net_content, 20)
        self.assert_stock(12)

    def test_managed_issue_cannot_be_swapped_to_a_native_item_or_resized(self):
        dispense = self.dispense()
        dispense.quantity = 3
        with self.assertRaisesMessage(ValidationError, "Cancel and recreate"):
            dispense.save(update_fields=["quantity"])
        other = baker.make("emr.FacilityLocation", facility=self.facility)
        dispense.quantity = 2
        dispense.item = baker.make(InventoryItem, product=self.product, location=other, net_content=20)
        with self.assertRaisesMessage(ValidationError, "Cancel and recreate"):
            dispense.save(update_fields=["item"])
        dispense.refresh_from_db()
        self.assertEqual((dispense.item_id, dispense.quantity), (self.item.pk, 2))
        self.assertEqual(StockMove.objects.count(), 1)

    def test_completed_patient_return_cannot_be_reopened_or_resized(self):
        self.dispense()
        delivery = self.patient_return(1)
        delivery.supplied_item_quantity = 2
        with self.assertRaisesMessage(ValidationError, "Cancel and recreate"):
            delivery.save(update_fields=["supplied_item_quantity"])
        delivery.refresh_from_db()
        delivery.status = "in_progress"
        with self.assertRaisesMessage(ValidationError, "Cannot reopen"):
            delivery.save(update_fields=["status"])
        delivery.refresh_from_db()
        self.assertEqual((delivery.status, delivery.supplied_item_quantity), ("completed", 1))
        self.assert_stock(11)

    def test_cannot_change_lot_or_remove_mapped_inventory(self):
        self.product.refresh_from_db()
        self.product.batch = {"lot_number": "L2"}
        with self.assertRaisesMessage(ValidationError, "correct the batch"):
            self.product.save(update_fields=["batch"])
        with self.assertRaisesMessage(ValidationError, "Cannot remove"):
            self.item.delete()
        self.assert_stock(12)

    def test_pending_returns_cannot_fund_new_dispenses(self):
        self.dispense(12)
        self.patient_return(4)
        with self.assertRaisesMessage(ValidationError, "Insufficient confirmed stock"):
            self.dispense(2)
        self.assertEqual(StockMove.objects.count(), 2)
        self.api.reset_mock()
        self.api.side_effect = self.odoo
        flush_moves()
        self.dispense(2)
        self.assert_stock(2)

    def test_return_requires_completed_issue_and_usable_goods(self):
        self.dispense(status="preparation")
        with self.assertRaisesMessage(ValidationError, "exceeds"):
            self.patient_return(1)
        order = baker.make("emr.DeliveryOrder", destination=self.location, patient=self.patient, status="in_progress")
        with self.assertRaisesMessage(ValidationError, "damaged"):
            self.view(SupplyDeliveryViewSet).perform_create(
                SupplyDelivery(
                    order=order,
                    supplied_item=self.product,
                    supplied_item_quantity=1,
                    status="completed",
                    supplied_item_condition="damaged",
                    delivery_type="product",
                )
            )
        self.assert_stock(10)

    def test_json_quantity_and_expiry_values_from_care_write_specs(self):
        self.product.expiration_date = self.line["expiration_date"]
        self.product.save(update_fields=["expiration_date"])
        self.dispense("3")
        self.patient_return("1")
        self.assert_stock(10)

    def test_removal_date_blocks_new_issues_between_snapshots_without_changing_expiry(self):
        removal = timezone.now() + timedelta(seconds=30)
        self.line["removal_date"] = removal.isoformat()
        reconcile()
        self.assert_stock(12)
        self.product.refresh_from_db()
        self.assertEqual(self.product.expiration_date.isoformat(), self.line["expiration_date"])
        self.assertEqual(OdooStock.objects.get().removal_date, removal)
        with patch("care_odoo_community.inventory.transfers.timezone.now", return_value=removal):
            with self.assertRaisesMessage(ValidationError, "removal date"):
                self.dispense()
        self.assertFalse(StockMove.objects.exists())
        self.line["removal_date"] = (timezone.now() - timedelta(hours=1)).isoformat()
        reconcile()
        self.assert_stock(0)
        self.line["removal_date"] = None
        reconcile()
        self.assertIsNone(OdooStock.objects.get().removal_date)
        self.assert_stock(12)

    def test_inconsistent_withdrawal_dates_across_shelves_reject_the_snapshot(self):
        other = baker.make("emr.FacilityLocation", facility=self.facility, status="active", inventory_usage="store")
        self.api.return_value = {
            "items": [
                self.line,
                {
                    **self.line,
                    "location_id": str(other.external_id),
                    "removal_date": timezone.now().isoformat(),
                },
            ]
        }
        with self.assertRaisesMessage(OdooError, "Conflicting batch removal"):
            reconcile()
        self.assert_stock(12)
        self.assertEqual(InventoryItem.objects.count(), 1)

    def test_no_patient_issue_when_odoo_cannot_reserve(self):
        for response in (
            OdooConnectionError("offline"),
            OdooError("no units"),
            {},
            {"state": "done"},
            {"event_id": "different", "move_id": 9, "state": "assigned", "available": "9"},
        ):
            with self.subTest(response=response):
                self.api.side_effect = [response]
                with self.assertRaises(OdooError), transaction.atomic():
                    self.dispense(3)
                self.assertFalse(MedicationDispense.objects.exists())
                self.assertFalse(StockMove.objects.exists())
                self.assert_stock(12)

    def test_preparation_rechecks_exact_move_before_handover(self):
        prepared = self.dispense(5, status="preparation")
        hold = StockMove.objects.get()
        self.assertEqual(hold.action, "hold_dispense")
        self.assertEqual(hold.reserved_move_id, 100)
        self.assertIsNotNone(hold.sent_at)
        self.assertEqual(flush_moves(), 0)
        self.assert_stock(7)
        prepared.status = "completed"
        for result in [
            OdooConnectionError("offline"),
            OdooError("withdrawn"),
            {"event_id": hold.event_id, "state": "assigned", "move_id": 101, "available": "7"},
        ]:
            self.api.side_effect = [result]
            with self.assertRaises(OdooError), transaction.atomic():
                self.view(MedicationDispenseViewSet).perform_update(prepared)
            self.assertEqual(MedicationDispense.objects.get().status, "preparation")
            self.assertEqual(StockMove.objects.get().action, "hold_dispense")
            self.assert_stock(7)
        self.api.side_effect = self.odoo
        self.view(MedicationDispenseViewSet).perform_update(prepared)
        self.assertEqual(StockMove.objects.get().action, "dispense")
        self.assertEqual(StockMove.objects.get().reserved_move_id, 100)
        self.assert_stock(7)
        self.assertEqual(flush_moves(), 1)
        self.assertEqual(flush_moves(), 0)

    def test_direct_handover_requires_matching_done_acknowledgement(self):
        dispense = self.dispense()
        event = StockMove.objects.get()
        self.assertEqual(event.event_id, f"{dispense.external_id}:dispense")
        self.assertIsNone(event.sent_at)
        self.assertEqual(event.reserved_move_id, 100)
        self.assertEqual(self.api.call_args.args[0], "api/care/inventory/reserve")
        for move_id, state in [(True, "done"), (101, "done"), (100, "assigned"), (100, "cancel")]:
            self.api.side_effect = [{"move_id": move_id, "state": state, "event_id": event.event_id}]
            self.assertEqual(flush_moves(), 0)
        self.assert_stock(10)
        self.api.side_effect = self.odoo
        self.assertEqual(flush_moves(), 1)
        self.assertEqual(self.api.call_args.args[0], "api/care/inventory/move")
        self.assert_stock(10)

    def test_snapshot_validates_patient_hold_and_never_deducts_twice(self):
        prepared = self.dispense(5, status="preparation")
        hold = {**self.api.call_args.args[1], "move_id": 100}
        self.assertEqual(hold["dispense_id"], str(prepared.external_id))
        self.line["quantity"] = "7"
        for holds in [[hold], [], [{**hold, "move_id": 101}], [{**hold, "quantity": "4"}], [hold]]:
            self.api.return_value = {"items": [self.line], "reservations": holds}
            reconcile()
            valid = holds == [hold]
            self.assert_stock(7 if valid else 0)
            self.assertEqual(bool(OdooStock.objects.get().synced_at), valid)
        for malformed in [{**hold, "dispense_id": str(uuid4())}, {**hold, "destination_id": str(uuid4())}]:
            self.api.return_value = {"items": [self.line], "reservations": [malformed]}
            with self.assertRaises(OdooError):
                reconcile()
        self.assertEqual(StockMove.objects.count(), 1)

    def test_disconnected_preparation_release_waits_for_odoo_and_refresh(self):
        dispense = self.dispense(4, status="preparation")
        dispense.status = "cancelled"
        self.view(MedicationDispenseViewSet).perform_update(dispense)
        release = StockMove.objects.get()
        self.assertEqual(release.action, "release_dispense")
        self.assertEqual(release.event_id, f"{dispense.external_id}:dispense")
        self.assert_stock(8)
        self.api.side_effect = [OdooConnectionError("offline")]
        with self.assertRaises(OdooConnectionError):
            flush_moves()
        self.assert_stock(8)
        self.api.side_effect = self.odoo
        self.api.reset_mock()
        self.assertEqual(send_stock_moves(self.item.pk), 1)
        self.assertEqual(
            [c.args[0] for c in self.api.call_args_list], ["api/care/inventory/release", "api/care/inventory/snapshot"]
        )
        self.assert_stock(12)

    def test_rolled_back_issue_recovers_only_orphaned_move(self):
        with transaction.atomic():
            self.dispense(3)
            hold = {**self.api.call_args.args[1], "move_id": 100}
            transaction.set_rollback(True)
        self.assertFalse(StockMove.objects.exists())
        self.api.return_value = {"items": [{**self.line, "quantity": "9"}], "reservations": [hold]}
        self.assertEqual(reconcile()["pending"], 1)
        release = StockMove.objects.get()
        self.assertEqual(release.action, "release_dispense")
        self.assertEqual(release.reserved_move_id, 100)
        self.assert_stock(9)
        self.api.return_value = {"items": [self.line], "reservations": []}
        self.assertEqual(reconcile()["sent"], 1)
        self.assert_stock(12)
        self.assertFalse(MedicationDispense.objects.exists())
