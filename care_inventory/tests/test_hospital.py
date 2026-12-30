"""Hospital pharmacy scenarios using native Odoo purchasing, reservations, returns and scrap."""

from datetime import timedelta
from uuid import uuid4

from odoo import Command, fields
from odoo.exceptions import ValidationError
from odoo.modules.module import load_script
from odoo.tests import TransactionCase, tagged

from odoo.addons.care_connector.authentication.authenticate_user import CareError

from ..controllers import Movement, Reservation, Stores
from ..knowledge import KnowledgeRequest


@tagged("post_install", "-at_install")
class TestHospitalInventory(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.user.group_ids += cls.env.ref("uom.group_uom")
        user = (
            cls.env["res.users"]
            .with_context(no_reset_password=True)
            .create(
                {
                    "name": "Hospital inventory sync",
                    "login": "hospital-inventory-test",
                    "group_ids": [
                        Command.set(
                            [
                                cls.env.ref(group).id
                                for group in (
                                    "base.group_user",
                                    "stock.group_stock_user",
                                    "care_connector.group_care_integration",
                                )
                            ]
                        )
                    ],
                }
            )
        )
        service = cls.env(user=user)
        cls.batches = service["care.stock.batch"]
        cls.events = service["care.stock.event"]
        cls.facility = str(uuid4())
        stores = Stores.model_validate(
            {
                "items": [
                    {"facility_id": cls.facility, "location_id": str(uuid4()), "name": name}
                    for name in ("Central pharmacy", "Emergency department")
                ]
            }
        )
        cls.stores = stores.items
        service["care.stock.location"]._ensure_stores(cls.stores)
        cls.pharmacy, cls.emergency = [
            cls.env["care.stock.location"].search([("location_uuid", "=", str(item.location_id))])
            for item in stores.items
        ]
        knowledge = KnowledgeRequest.model_validate(
            {
                "items": [
                    {
                        "facility_id": cls.facility,
                        "knowledge_id": str(uuid4()),
                        "name": "Sterile saline 10 mL",
                        "product_type": "medication",
                        "unit_system": "http://unitsofmeasure.org",
                        "unit_code": "{ampoule}",
                        "unit_display": "ampoule",
                        "active": True,
                        "revision": 1,
                    }
                ]
            }
        )
        (product,) = service["product.template"]._care_sync_knowledge(knowledge.items)
        cls.product = cls.env["product.product"].browse(product["product_id"])
        cls.pack = cls.env["uom.uom"].create(
            {
                "name": "Box of 12 ampoules",
                "relative_factor": 12,
                "relative_uom_id": cls.product.uom_id.id,
            }
        )
        cls.product.uom_ids = [Command.link(cls.pack.id)]
        cls.vendor = cls.env["res.partner"].create({"name": "Medical supplies wholesaler"})
        cls.lot = cls.env["stock.lot"].create(
            {
                "name": "NS-001",
                "product_id": cls.product.id,
                "company_id": cls.env.company.id,
                "expiration_date": fields.Datetime.now() + timedelta(days=180),
            }
        )

    def receive(self, store, boxes, lot=None):
        order = self.env["purchase.order"].create(
            {
                "partner_id": self.vendor.id,
                "picking_type_id": store.receipt_type_id.id,
                "order_line": [
                    Command.create(
                        {
                            "product_id": self.product.id,
                            "product_qty": boxes,
                            "uom_id": self.pack.id,
                            "price_unit": 24,
                        }
                    )
                ],
            }
        )
        order.button_confirm()
        receipt = order.picking_ids
        move = receipt.move_ids
        self.assertEqual(move.location_dest_id, store.location_id)
        if not move.move_line_ids:
            move.quantity = move.product_uom_qty
        move.move_line_ids.lot_id = lot or self.lot
        move.picked = True
        receipt.button_validate()
        self.assertEqual(receipt.state, "done")
        self.assertEqual(order.order_line.qty_received, boxes)
        return receipt

    def row(self, store, lot=None):
        rows = [
            row
            for row in self.batches._snapshot()
            if row["location_id"] == store.location_uuid and row["lot_number"] == (lot or self.lot).name
        ]
        self.assertEqual(len(rows), 1)
        return rows[0]

    def request(self, quantity, *, dispense=False, store=None):
        store = store or self.pharmacy
        common = {
            "facility_id": self.facility,
            "product_id": self.row(store)["product_id"],
            "location_id": store.location_uuid,
            "quantity": str(quantity),
        }
        source = str(uuid4())
        if dispense:
            return Reservation.model_validate(
                {**common, "dispense_id": source, "event_id": f"{source}:dispense"}
            )
        return Reservation.model_validate(
            {
                **common,
                "destination_id": self.emergency.location_uuid,
                "order_id": str(uuid4()),
                "event_id": f"{source}:transfer",
            }
        )

    def test_removal_date_stops_issues_before_expiration(self):
        self.receive(self.pharmacy, 1)
        self.lot.removal_date = fields.Datetime.now() - timedelta(days=1)
        self.assertGreater(self.lot.expiration_date, fields.Datetime.now())
        quant = self.env["stock.quant"]._care_loose_stock(self.product, self.pharmacy.location_id, self.lot)
        self.assertEqual(quant.quantity, 12)
        self.assertEqual(quant.available_quantity, 0)
        with self.subTest("snapshot"):
            row = self.row(self.pharmacy)
            self.assertEqual(row["quantity"], "0.000000")
            self.assertLess(row["removal_date"], row["expiration_date"])
        with self.subTest("dispense"), self.assertRaises(CareError):
            self.events._reserve(self.request(1, dispense=True))
        with self.subTest("transfer"), self.assertRaises(CareError):
            self.events._reserve(self.request(1))

    def test_vendor_return_from_store_receipt(self):
        receipt = self.receive(self.pharmacy, 2)
        self.assertEqual(self.row(self.pharmacy)["quantity"], "24.000000")
        returned = receipt._create_return()
        self.assertEqual(returned.location_id, self.pharmacy.location_id)
        self.assertEqual(returned.location_dest_id, receipt.location_id)
        self.assertEqual(returned.move_ids.location_dest_id.usage, "supplier")
        returned.move_ids.product_uom_qty = self.pack._compute_quantity(1, returned.move_ids.uom_id)
        returned.action_assign()
        self.assertEqual(returned.move_ids.move_line_ids.lot_id, self.lot)
        self.assertEqual(self.row(self.pharmacy)["quantity"], "12.000000")
        returned.move_ids.picked = True
        returned.button_validate()
        self.assertEqual(returned.state, "done")
        self.assertEqual(receipt.move_ids.purchase_line_id.qty_received, 1)
        self.assertEqual(self.row(self.pharmacy)["quantity"], "12.000000")

    def test_repeated_receipts_across_stores_and_patient_return(self):
        self.receive(self.pharmacy, 2)
        self.receive(self.emergency, 1)
        self.receive(self.pharmacy, 1)
        central = self.row(self.pharmacy)
        ward = self.row(self.emergency)
        self.assertEqual(central["quantity"], "36.000000")
        self.assertEqual(ward["quantity"], "12.000000")
        self.assertEqual(central["product_id"], ward["product_id"])
        dispense = self.request(5, dispense=True, store=self.emergency)
        self.events._reserve(dispense)
        issue = self.events._apply(dispense)
        self.assertEqual(self.row(self.emergency)["quantity"], "7.000000")
        self.assertEqual(self.row(self.pharmacy), central)
        returned = Movement.model_validate(
            {
                **dispense.model_dump(),
                "event_id": f"{uuid4()}:return",
                "return_order_id": str(uuid4()),
                "quantity": "2",
            }
        )
        with self.assertRaises(CareError):
            self.events._apply(returned.model_copy(update={"location_id": self.pharmacy.location_uuid}))
        refund = self.events._apply(returned)
        self.assertEqual(refund.move_id.origin_returned_move_id, issue.move_id)
        self.assertEqual(self.events._apply(returned), refund)
        self.assertEqual(self.row(self.emergency)["quantity"], "9.000000")
        self.assertEqual(self.row(self.pharmacy), central)

    def test_expiry_after_reservation(self):
        self.receive(self.pharmacy, 1)
        delivery = self.request(7)
        hold = self.events._reserve(delivery)
        self.lot.expiration_date = fields.Datetime.now() - timedelta(hours=1)
        self.assertEqual(self.row(self.pharmacy)["quantity"], "0.000000")
        self.assertEqual(self.row(self.emergency)["quantity"], "0.000000")
        with self.assertRaises(CareError):
            self.events._apply(delivery)
        self.assertEqual(hold.move_state, "assigned")
        self.assertEqual(self.events._release(delivery).move_state, "cancel")
        self.assertFalse(self.events._reservations())
        self.assertEqual(self.row(self.pharmacy)["quantity"], "0.000000")
        stock = self.env["stock.quant"]._care_loose_stock(self.product, self.pharmacy.location_id, self.lot)
        self.assertEqual(stock.quantity, 12)
        self.assertEqual(stock.reserved_quantity, 0)

    def test_batch_recall_during_transfer_and_patient_return(self):
        self.receive(self.pharmacy, 1)
        self.receive(self.emergency, 1)
        issue = self.request(2, dispense=True, store=self.emergency)
        self.events._reserve(issue)
        self.events._apply(issue)
        delivery = self.request(7)
        hold = self.events._reserve(delivery)
        batch = hold.batch_id.with_env(self.env)
        batch.suspended = True
        with self.assertRaises(CareError):
            self.events._apply(delivery)
        self.assertEqual(self.events._release(delivery).move_state, "cancel")
        returned = Movement.model_validate(
            {
                **issue.model_dump(),
                "event_id": f"{uuid4()}:return",
                "return_order_id": str(uuid4()),
                "quantity": "1",
            }
        )
        self.assertEqual(self.events._apply(returned).move_state, "done")
        for store in (self.pharmacy, self.emergency):
            self.assertEqual(self.row(store)["quantity"], "0.000000")
            with self.assertRaises(CareError):
                self.events._reserve(self.request(1, dispense=True, store=store))
        stock = self.env["stock.quant"]._care_loose_stock(self.product, self.emergency.location_id, self.lot)
        self.assertEqual(stock.quantity, 11)

    def test_dispose_damaged_ampoules_during_dispatch(self):
        self.receive(self.pharmacy, 1)
        request = self.request(8)
        hold = self.events._reserve(request)
        self.assertEqual(hold._reservation_response()["available"], "4.000000")

        def dispose(quantity):
            line = {
                "company_id": self.env.company.id,
                "product_id": self.product.id,
                "location_id": self.pharmacy.location_id.id,
                "uom_id": self.product.uom_id.id,
                "location_dest_id": self.env.company.scrap_location_id.id,
            }
            scrap = self.env["stock.move"].create(
                {
                    **line,
                    "is_scrap": True,
                    "product_uom_qty": quantity,
                    "move_line_ids": [Command.create({**line, "lot_id": self.lot.id, "quantity": quantity})],
                }
            )
            scrap.action_scrap()
            self.assertEqual(scrap.state, "done")

        with self.assertRaises(ValidationError):
            dispose(5)
        dispose(4)
        self.assertEqual(self.row(self.pharmacy)["quantity"], "0.000000")
        self.assertEqual(self.events._reserve(request)._reservation_response()["available"], "0.000000")
        with self.assertRaises(CareError):
            self.events._reserve(self.request(1, dispense=True))
        self.assertEqual(self.events._apply(request), hold)
        self.assertEqual(self.row(self.pharmacy)["quantity"], "0.000000")
        self.assertEqual(self.row(self.emergency)["quantity"], "8.000000")

    def test_upgrade_repairs_missing_vendor_routes_and_keeps_custom_configuration(self):
        original = self.pharmacy.receipt_type_id
        other = self.emergency.receipt_type_id
        original.return_picking_type_id = False
        custom = other.warehouse_id.int_type_id
        other.return_picking_type_id = custom
        upgrade = load_script(
            "care_inventory/upgrades/20.0.2.2.0/post-vendor-returns.py", "care_inventory_vendor_returns"
        )
        for _ in range(2):
            upgrade.migrate(self.env.cr, "20.0.2.1.0")
            self.assertEqual(original.return_picking_type_id, original.warehouse_id.out_type_id)
            self.assertEqual(other.return_picking_type_id, custom)
        original.return_picking_type_id = False
        self.events.env["care.stock.location"]._ensure_stores(self.stores)
        self.assertEqual(original.return_picking_type_id, original.warehouse_id.out_type_id)
        self.assertEqual(other.return_picking_type_id, custom)

    def test_receipt_waiting_for_expiry_does_not_hide_other_lots(self):
        self.receive(self.pharmacy, 1)
        unknown = self.env["stock.lot"].create(
            {
                "name": "NS-002",
                "product_id": self.product.id,
                "company_id": self.env.company.id,
            }
        )
        self.receive(self.pharmacy, 2, unknown)
        good = self.row(self.pharmacy)
        waiting = self.row(self.pharmacy, unknown)
        self.assertEqual(good["quantity"], "12.000000")
        self.assertEqual(waiting["quantity"], "0.000000")
        self.assertIsNone(waiting["expiration_date"])
        self.assertNotEqual(good["product_id"], waiting["product_id"])
        unknown.expiration_date = fields.Datetime.now() + timedelta(days=90)
        corrected = self.row(self.pharmacy, unknown)
        self.assertEqual(corrected["product_id"], waiting["product_id"])
        self.assertEqual(corrected["quantity"], "24.000000")
        self.assertEqual(self.row(self.pharmacy), good)

    def test_ward_and_patient_compete_for_one_batch(self):
        self.receive(self.pharmacy, 1)
        transfer = self.request(8)
        patient = self.request(4, dispense=True)
        ward_hold = self.events._reserve(transfer)
        with self.assertRaises(CareError):
            self.events._reserve(self.request(5, dispense=True))
        patient_hold = self.events._reserve(patient)
        self.assertEqual(self.row(self.pharmacy)["quantity"], "0.000000")
        reservations = {row["move_id"]: row for row in self.events._reservations()}
        self.assertEqual(reservations[patient_hold.move_id.id]["dispense_id"], str(patient.dispense_id))
        self.assertNotIn("order_id", reservations[patient_hold.move_id.id])
        self.assertEqual(reservations[ward_hold.move_id.id]["order_id"], str(transfer.order_id))
        self.assertNotIn("dispense_id", reservations[ward_hold.move_id.id])
        self.events._apply(transfer)
        self.assertEqual(self.row(self.emergency)["quantity"], "8.000000")
        self.assertEqual(self.row(self.pharmacy)["quantity"], "0.000000")
        self.assertEqual(self.events._apply(patient), patient_hold)
        self.assertFalse(self.events._reservations())
        self.assertEqual(self.row(self.pharmacy)["quantity"], "0.000000")
