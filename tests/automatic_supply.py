"""Run from CARE with this directory on PYTHONPATH. See docs/inventory-care.md."""

import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch
from uuid import UUID, uuid4

from care.emr.models.inventory_item import InventoryItem
from care.emr.models.product import Product
from care.emr.models.medication_dispense import MedicationDispense
from care.emr.models.supply_delivery import DeliveryOrder, SupplyDelivery
from care.emr.resources.inventory.supply_delivery.cancel_delivery_order import (
    cancel_supply_deliveries,
)
from care_odoo_community.connector.connector import OdooConnector, OdooError
from care_odoo_community.inventory.sync import reconcile, sync_inventory
from care_odoo_community.inventory.tasks import send_stock_moves
from care_odoo_community.models import KnowledgeEntry, OdooStore, StockMove
from care_odoo_community.settings import plugin_settings
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from model_bakery import baker
from rest_framework.test import APITestCase


@skipUnless(
    os.environ.get("CARE_ODOO_AUTO_E2E") == "1",
    "Requires the disposable careverified Odoo database",
)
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
        emergency = store("Emergency", "f67fb567-9e3b-4e6a-85fb-a5c7e404ce12")
        knowledge = baker.make(
            "emr.ProductKnowledge",
            facility=facility,
            name="Sample tablet",
            status="active",
            slug=f"f-{facility.external_id}-sample-tablet",
            product_type="medication",
            base_unit={
                "system": "http://unitsofmeasure.org",
                "code": "{tbl}",
                "display": "Tablet",
            },
            external_id=UUID("c08ae2b6-504e-4163-bfbc-8135da97cd94"),
        )
        status = OdooConnector.call_api("api/care/status", {}, "GET")
        self.assertTrue(status["capabilities"]["transfer_reservations"])
        self.assertTrue(status["capabilities"]["dispense_reservations"])
        setup = sync_inventory()
        self.assertEqual(setup["knowledge"]["pending"], 0)
        self.assertEqual(OdooStore.objects.count(), 3)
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
            response = (self.client.put if pk else self.client.post)(
                path, body, format="json"
            )
            self.assertEqual(response.status_code, 200, response.data)
            return response.data["id"]

        stock = {
            "facility_id": str(facility.external_id),
            "location_id": str(origin.external_id),
            "product_id": str(product.external_id),
        }

        def odoo_balances(expected_source, expected_target):
            snapshot = OdooConnector.call_api("api/care/inventory/snapshot", {})
            free = {
                row["location_id"]: Decimal(row["quantity"])
                for row in snapshot["items"]
                if row["product_id"] == stock["product_id"]
                and row["facility_id"] == stock["facility_id"]
            }
            self.assertEqual(free[stock["location_id"]], expected_source)
            self.assertEqual(free.get(str(destination.external_id), 0), expected_target)
            return snapshot["reservations"]

        def delivery_request(quantity, source=item, target=destination):
            order = baker.make(
                DeliveryOrder,
                origin=source.location,
                destination=target,
                status="in_progress",
                created_by=user,
                updated_by=user,
            )
            return order, {
                "order": str(order.external_id),
                "supplied_inventory_item": str(source.external_id),
                "supplied_item_quantity": quantity,
                "status": "in_progress",
                "supplied_item_condition": "normal",
            }

        def dispatch(quantity):
            order, payload = delivery_request(quantity)
            line = call("supply_delivery-list", payload)
            # Dispatch must reserve the actual Odoo lot before any worker or reconciliation runs.
            reservations = odoo_balances(20 - quantity, 0)
            self.assertIsInstance(reservations, list)
            self.assertEqual(len(reservations), 1)
            reservation = reservations[0]
            self.assertIsInstance(reservation["quantity"], str)
            self.assertEqual(Decimal(reservation["quantity"]), quantity)
            self.assertIs(type(reservation["move_id"]), int)
            self.assertGreater(reservation["move_id"], 0)
            self.assertEqual(
                reservation,
                {
                    **stock,
                    "event_id": f"{line}:transfer",
                    "order_id": str(order.external_id),
                    "destination_id": str(destination.external_id),
                    "quantity": reservation["quantity"],
                    "move_id": reservation["move_id"],
                },
            )
            return order, line

        order, line = dispatch(4)
        balances("dispatched", 16, 0)
        patient = baker.make("emr.Patient")
        encounter = baker.make("emr.Encounter", patient=patient, facility=facility)
        request = baker.make(
            "emr.MedicationRequest",
            patient=patient,
            encounter=encounter,
            requested_product=knowledge,
            status="active",
            intent="order",
            do_not_perform=False,
        )
        issue = {
            "authorizing_request": str(request.external_id),
            "patient": str(patient.external_id),
            "encounter": str(encounter.external_id),
            "item": str(item.external_id),
            "location": str(origin.external_id),
            "status": "completed",
        }
        blocked = self.client.post(
            reverse("medication-dispense-list"),
            {**issue, "quantity": 17},
            format="json",
        )
        self.assertContains(blocked, "does not have enough stock", status_code=400)
        balances("blocked competing CARE issue", 16, 0)
        competing = "cf14c7df-78fa-4f9a-9b09-895767738ed4"
        with self.assertRaisesRegex(
            OdooError, "Insufficient unreserved stock"
        ) as rejected:
            OdooConnector.call_api(
                "api/care/inventory/reserve",
                {
                    **stock,
                    "event_id": f"{competing}:dispense",
                    "dispense_id": competing,
                    "quantity": "17",
                },
            )
        self.assertEqual(rejected.exception.http_status, 400)
        self.assertEqual(odoo_balances(16, 0)[0]["event_id"], f"{line}:transfer")
        reconcile()
        balances("held through refresh", 16, 0)

        def ward_status():
            response = self.client.get(
                "/api/care_odoo_community/inventory/status/",
                {"location_id": str(destination.external_id)},
            )
            self.assertEqual(response.status_code, 200, response.data)
            return response.json()

        self.assertTrue(ward_status()["active"])
        self.assertIn(
            str(order.external_id), ward_status()["blocked_receipt_order_ids"]
        )
        same_user = self.client.put(
            reverse("supply_delivery-detail", kwargs={"external_id": line}),
            {"status": "completed", "supplied_item_condition": "normal"},
            format="json",
        )
        self.assertEqual(same_user.status_code, 403, same_user.data)
        self.client.force_authenticate(user=baker.make("users.User", is_superuser=True))
        self.assertFalse(ward_status()["blocked_receipt_order_ids"])
        call(
            "supply_delivery-detail",
            {"status": "completed", "supplied_item_condition": "normal"},
            line,
        )
        balances("queued", 16, 0)
        self.assertIn(str(order.external_id), ward_status()["pending_order_ids"])
        self.assertEqual(send_stock_moves(item.pk), 1)
        self.assertFalse(ward_status()["pending_order_ids"])
        self.client.force_authenticate(user=user)
        balances("confirmed", 16, 4)
        self.assertEqual(odoo_balances(16, 4), [])
        # Simulate a missing acknowledgement after the internal move was committed.
        StockMove.objects.update(sent_at=None)
        self.assertEqual(reconcile()["sent"], 1)
        balances("replayed", 16, 4)
        cancel_supply_deliveries(order, "entered_in_error", user)
        self.assertEqual(reconcile()["sent"], 1)
        balances("reversed", 20, 0)

        abandoned, _ = dispatch(5)
        balances("second dispatch", 15, 0)
        cancel_supply_deliveries(abandoned, "abandoned", user)
        reconcile()
        balances("abandoned before receipt", 20, 0)
        self.assertEqual(odoo_balances(20, 0), [])

        # A later write in CARE can still roll back the local transaction after Odoo commits.
        # The next snapshot must recover that remote reservation without a manual release.
        with transaction.atomic():
            dispatch(6)
            transaction.set_rollback(True)
        self.assertEqual(len(odoo_balances(14, 0)), 1)
        self.assertEqual(reconcile()["pending"], 1)
        balances("recovering aborted dispatch", 14, 0)
        self.assertEqual(reconcile()["sent"], 1)
        self.assertEqual(odoo_balances(20, 0), [])
        balances("released aborted dispatch", 20, 0)

        # Competing requests each fit separately. Only one can reserve the same units.
        barrier = Barrier(2)

        def compete(index):
            identity = str(uuid4())
            payload = {**stock, "quantity": "14"}
            if index:
                payload.update(
                    event_id=f"{identity}:transfer",
                    order_id=str(uuid4()),
                    destination_id=str(destination.external_id),
                )
            else:
                payload.update(event_id=f"{identity}:dispense", dispense_id=identity)
            barrier.wait(timeout=10)
            try:
                return payload, OdooConnector.call_api(
                    "api/care/inventory/reserve", payload
                )
            except OdooError as exc:
                self.assertEqual(exc.http_status, 400)
                self.assertRegex(
                    str(exc), "Insufficient unreserved stock|being updated"
                )
                return payload, None

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(compete, range(2)))
        winners = [(payload, ack) for payload, ack in results if ack]
        try:
            self.assertEqual(len(winners), 1)
            self.assertEqual(
                odoo_balances(6, 0)[0]["move_id"], winners[0][1]["move_id"]
            )
            # CARE still shows the last snapshot. Dispatch must check Odoo before accepting the line.
            denied = self.client.post(
                reverse("medication-dispense-list"),
                {**issue, "quantity": 7},
                format="json",
            )
            self.assertContains(
                denied, "Insufficient unreserved stock", status_code=400
            )
            self.assertFalse(MedicationDispense.objects.exists())
            order, payload = delivery_request(7)
            denied = self.client.post(
                reverse("supply_delivery-list"), payload, format="json"
            )
            self.assertContains(
                denied, "Insufficient unreserved stock", status_code=400
            )
            self.assertFalse(SupplyDelivery.objects.filter(order=order).exists())
            self.assertFalse(
                StockMove.objects.filter(order_id=order.external_id).exists()
            )
        finally:
            for payload, _ in winners:
                OdooConnector.call_api("api/care/inventory/release", payload)
        self.assertEqual(odoo_balances(20, 0), [])

        self.assertEqual(Product.objects.count(), 1)
        # A fresh snapshot is not permission to hand out units while Odoo is unreachable.
        with patch.object(plugin_settings, "CARE_ODOO_PORT", "1"):
            offline = self.client.post(
                reverse("medication-dispense-list"),
                {**issue, "quantity": 2},
                format="json",
            )
        self.assertContains(offline, "Unable to reach Odoo", status_code=400)
        self.assertFalse(MedicationDispense.objects.exists())
        balances("disconnected counter", 20, 0)
        # The remote commit can outlive a local rollback, including a failed billing line.
        with transaction.atomic():
            call("medication-dispense-list", {**issue, "quantity": 5})
            transaction.set_rollback(True)
        self.assertEqual(len(odoo_balances(15, 0)), 1)
        self.assertEqual(reconcile()["pending"], 1)
        self.assertEqual(reconcile()["sent"], 1)
        self.assertEqual(odoo_balances(20, 0), [])
        balances("recovered patient reservation", 20, 0)

        def prepare():
            line_id = call(
                "medication-dispense-list",
                {**issue, "status": "preparation", "quantity": 3},
            )
            held = odoo_balances(17, 0)
            self.assertEqual(len(held), 1)
            self.assertEqual(held[0]["event_id"], f"{line_id}:dispense")
            self.assertEqual(reconcile()["sent"], 0)
            balances("preparation survives refresh", 17, 0)
            return line_id, held[0]["move_id"]

        prepared, _ = prepare()
        call("medication-dispense-detail", {"status": "cancelled"}, prepared)
        balances("release waiting for Odoo", 17, 0)
        self.assertEqual(reconcile()["sent"], 1)
        self.assertEqual(odoo_balances(20, 0), [])
        balances("released preparation", 20, 0)

        dispense, move_id = prepare()
        with patch.object(plugin_settings, "CARE_ODOO_PORT", "1"):
            offline = self.client.put(
                reverse("medication-dispense-detail", kwargs={"external_id": dispense}),
                {"status": "completed"},
                format="json",
            )
        self.assertContains(offline, "Unable to reach Odoo", status_code=400)
        self.assertEqual(
            MedicationDispense.objects.get(external_id=dispense).status, "preparation"
        )
        self.assertEqual(odoo_balances(17, 0)[0]["move_id"], move_id)
        call("medication-dispense-detail", {"status": "completed"}, dispense)
        self.assertEqual(
            StockMove.objects.get(dispense_id=dispense).reserved_move_id, move_id
        )
        self.assertEqual(odoo_balances(17, 0)[0]["move_id"], move_id)
        repeat = self.client.post(
            reverse("medication-dispense-list"), {**issue, "quantity": 1}, format="json"
        )
        self.assertEqual(repeat.status_code, 400, repeat.data)
        self.assertEqual(reconcile()["sent"], 1)
        balances("dispensed", 17, 0)
        call("medication-dispense-detail", {"status": "cancelled"}, dispense)
        self.assertEqual(reconcile()["sent"], 1)
        balances("final", 20, 0)

        # Rehearse a three-counter shift, then undo the transfers in reverse
        # order so the disposable Odoo company can run the exercise again.
        receiver = baker.make("users.User", is_superuser=True)

        def count_stores(central, ward, er):
            balances("three stores", central, ward)
            actual = InventoryItem.objects.filter(location=emergency).first()
            self.assertEqual(actual.net_content if actual else 0, er)

        def receive(line_id, source, *, try_damaged=False):
            self.client.force_authenticate(user=receiver)
            if try_damaged:
                rejected = self.client.put(
                    reverse("supply_delivery-detail", kwargs={"external_id": line_id}),
                    {"status": "completed", "supplied_item_condition": "damaged"},
                    format="json",
                )
                self.assertContains(rejected, "damaged stock", status_code=400)
            call(
                "supply_delivery-detail",
                {"status": "completed", "supplied_item_condition": "normal"},
                line_id,
            )
            self.assertEqual(send_stock_moves(source.pk), 1)
            self.client.force_authenticate(user=user)

        abandoned, payload = delivery_request(5, target=emergency)
        with patch.object(plugin_settings, "CARE_ODOO_PORT", "1"):
            offline = self.client.post(
                reverse("supply_delivery-list"), payload, format="json"
            )
        self.assertContains(offline, "Unable to reach Odoo", status_code=400)
        count_stores(20, 0, 0)
        call("supply_delivery-list", payload)
        count_stores(15, 0, 0)
        cancel_supply_deliveries(abandoned, "abandoned", user)
        self.assertEqual(send_stock_moves(item.pk), 1)
        count_stores(20, 0, 0)

        first_order, first_line = dispatch(6)
        count_stores(14, 0, 0)
        receive(first_line, item, try_damaged=True)
        count_stores(14, 6, 0)
        ward_item = InventoryItem.objects.get(location=destination)
        next_order, payload = delivery_request(2, source=ward_item, target=emergency)
        next_line = call("supply_delivery-list", payload)
        count_stores(14, 4, 0)
        receive(next_line, ward_item)
        count_stores(14, 4, 2)
        self.assertFalse(StockMove.objects.filter(sent_at=None).exists())
        cancel_supply_deliveries(next_order, "entered_in_error", user)
        self.assertEqual(send_stock_moves(ward_item.pk), 1)
        count_stores(14, 6, 0)
        cancel_supply_deliveries(first_order, "entered_in_error", user)
        self.assertEqual(send_stock_moves(item.pk), 1)
        count_stores(20, 0, 0)
        self.assertEqual(odoo_balances(20, 0), [])
