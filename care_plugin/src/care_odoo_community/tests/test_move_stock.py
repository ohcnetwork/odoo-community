import json
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.core.management import CommandError, call_command
from django.test import TestCase
from django.utils import timezone
from model_bakery import baker

from care_odoo_community.connector.connector import OdooConnectionError, OdooConnector
from care_odoo_community.models import OdooStock, OdooStore
from care_odoo_community.settings import plugin_settings


class MoveStockTests(TestCase):
    """The Odoo half, cloud/care/opening_stock.py, is played by the lines the export returned."""

    def setUp(self):
        self.enterContext(patch.object(plugin_settings, "CARE_ODOO_INVENTORY_SYNC", True))
        self.enterContext(patch.object(OdooConnector, "call_api", side_effect=self.request))
        self.facility = baker.make("facility.Facility", created_by=baker.make("users.User"))
        self.pharmacy, self.stores = self.location(), self.location()
        self.knowledge = baker.make(
            "emr.ProductKnowledge",
            facility=self.facility,
            status="active",
            product_type="medication",
            name="Example tablets",
            base_unit={"system": "http://unitsofmeasure.org", "code": "{tbl}"},
        )
        self.stock, self.offline = [], False
        self.item = self.batch("L1", 20)

    def location(self):
        return baker.make(
            "emr.FacilityLocation", facility=self.facility, status="active", inventory_usage="store", name="Store"
        )

    def batch(self, lot, quantity, location=None):
        product = baker.make(
            "emr.Product",
            facility=self.facility,
            product_knowledge=self.knowledge,
            product_type="medication",
            status="active",
            batch={"lot_number": lot} if lot else {},
            expiration_date=timezone.now() + timedelta(days=90),
        )
        return baker.make(
            "emr.InventoryItem",
            location=location or self.stores,
            product=product,
            status="active",
            net_content=quantity,
        )

    def request(self, endpoint, data, *args, **kwargs):
        if self.offline:
            raise OdooConnectionError("Odoo unavailable")
        if endpoint.endswith("/knowledge"):
            return {
                "items": [
                    {"knowledge_id": item["knowledge_id"], "revision": item["revision"], "product_id": 318}
                    for item in data["items"]
                ]
            }
        if endpoint.endswith("/stores"):
            pks = {str(loc.external_id): loc.pk for loc in (self.pharmacy, self.stores)}
            return {
                "items": [
                    {"location_id": item["location_id"], "odoo_location_id": pks[item["location_id"]]}
                    for item in data["items"]
                ]
            }
        pks = {str(loc.external_id): loc.pk for loc in (self.pharmacy, self.stores)}
        return {
            "items": [
                {
                    "facility_id": line["facility_id"],
                    "location_id": line["location_id"],
                    "product_id": line["product_id"],
                    "knowledge_id": line["knowledge_id"],
                    "odoo_location_id": pks[line["location_id"]],
                    "odoo_product_id": 318,
                    "unit_system": "http://unitsofmeasure.org",
                    "unit_code": "{tbl}",
                    "quantity": f"{line['quantity']}.000000",
                    "lot_number": line["lot"],
                    "expiration_date": line["expiry"],
                }
                for line in self.stock
            ]
        }

    def export(self):
        out = StringIO()
        call_command("move_stock_to_odoo", "export", stdout=out, stderr=StringIO())
        self.stock = json.loads(out.getvalue())
        return {line["lot"]: line["quantity"] for line in self.stock}

    def test_balances_survive_the_move(self):
        self.batch("L2", 0)
        self.assertEqual(self.export(), {"L1": 20, "L2": 0})
        call_command("move_stock_to_odoo", "finish", stdout=StringIO())
        self.item.refresh_from_db()
        self.assertEqual(self.item.net_content, 20)
        self.assertEqual((OdooStore.objects.count(), OdooStock.objects.count()), (2, 2))

    def test_units_on_their_way_go_back_to_the_sender(self):
        order = baker.make("emr.DeliveryOrder", origin=self.stores, destination=self.pharmacy, status="in_progress")
        delivery = baker.make(
            "emr.SupplyDelivery",
            order=order,
            supplied_inventory_item=self.item,
            supplied_item_quantity=5,
            status="in_progress",
        )
        self.assertEqual(self.export(), {"L1": 25})
        delivery.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual((delivery.status, order.status), ("abandoned", "abandoned"))
        # A second export, after a failure in Odoo, must not count them twice
        self.assertEqual(self.export(), {"L1": 25})

    def test_unfinished_preparation_is_cancelled(self):
        encounter = baker.make("emr.Encounter", facility=self.facility, patient=baker.make("emr.Patient"))
        with patch.object(plugin_settings, "CARE_ODOO_INVENTORY_SYNC", False):
            dispense = baker.make(
                "emr.MedicationDispense",
                item=self.item,
                location=self.stores,
                encounter=encounter,
                patient=encounter.patient,
                quantity=3,
                status="preparation",
            )
        self.assertEqual(self.export(), {"L1": 23})
        dispense.refresh_from_db()
        self.assertEqual(dispense.status, "cancelled")

    def test_missing_and_repeated_lot_numbers_become_unique(self):
        self.batch("", 4)
        self.batch("L1", 6, self.pharmacy)
        lots = self.export()
        self.assertEqual(sorted(lots.values()), [4, 6, 20])
        self.assertEqual(lots["L1"], 20)

    def test_odoo_failure_after_the_export_keeps_the_balances_for_the_next_run(self):
        self.export()
        self.offline = True
        with self.assertRaises((CommandError, OdooConnectionError)):
            call_command("move_stock_to_odoo", "finish", stdout=StringIO())
        self.item.refresh_from_db()
        self.assertEqual(self.item.net_content, 20)
        self.offline = False
        self.assertEqual(self.export(), {"L1": 20})
        call_command("move_stock_to_odoo", "finish", stdout=StringIO())
        self.item.refresh_from_db()
        self.assertEqual((self.item.net_content, OdooStore.objects.count()), (20, 2))
        # Once the stores are connected there is nothing left to move
        self.assertEqual(self.export(), {})
