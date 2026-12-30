"""Receive purchase packs and issue or transfer only loose units on the exact shelf."""

from datetime import timedelta
from uuid import UUID, uuid4

from pydantic import ValidationError as RequestError

from odoo import Command, fields
from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase, tagged

from odoo.addons.care_connector.authentication.authenticate_user import CareError

from ..controllers import Movement, Stores, Transfer
from ..knowledge import KnowledgeRequest


@tagged("post_install", "-at_install")
class TestAutomaticReceipts(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["res.users"].browse(1).group_ids += cls.env.ref("uom.group_uom")
        user = (
            cls.env["res.users"]
            .with_context(no_reset_password=True)
            .create(
                {
                    "name": "CARE supply",
                    "login": "care-supply-test",
                    "group_ids": [
                        Command.set(
                            [
                                cls.env.ref(module).id
                                for module in (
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
        cls.locations = [str(uuid4()), str(uuid4())]
        cls.stores = Stores.model_validate(
            {
                "items": [
                    {"facility_id": cls.facility, "location_id": location, "name": name}
                    for location, name in zip(cls.locations, ["Central pharmacy", "Ward"])
                ]
            }
        )
        cls.service = service["care.stock.location"]
        cls.links = cls.service._ensure_stores(cls.stores.items)
        cls.store = cls.env["care.stock.location"].search([("location_uuid", "=", cls.locations[0])])
        cls.destination = cls.env["care.stock.location"].search([("location_uuid", "=", cls.locations[1])])
        cls.definition = {
            "facility_id": cls.facility,
            "knowledge_id": str(uuid4()),
            "name": "Example tablet",
            "product_type": "medication",
            "unit_system": "http://unitsofmeasure.org",
            "unit_code": "{tbl}",
            "unit_display": "tablet",
            "active": True,
            "revision": 1,
        }
        cls.template = service["product.template"]
        (item,) = cls.template._care_sync_knowledge(KnowledgeRequest(items=[cls.definition]).items)
        cls.product = cls.env["product.product"].browse(item["product_id"])
        cls.lot = cls.env["stock.lot"].create(
            {
                "name": "A-100",
                "product_id": cls.product.id,
                "company_id": cls.env.company.id,
                "expiration_date": fields.Datetime.now() + timedelta(days=365),
            }
        )
        cls.pack = cls.env["uom.uom"].create(
            {
                "name": "Strip of ten",
                "relative_factor": 10,
                "relative_uom_id": cls.product.uom_id.id,
            }
        )
        cls.product.uom_ids = [Command.link(cls.pack.id)]
        cls.vendor = cls.env["res.partner"].create({"name": "Example supplier"})

    def snapshot(self):
        return {
            row["location_id"]: row
            for row in self.batches._snapshot()
            if row.get("knowledge_id") == self.definition["knowledge_id"]
        }

    def receive(self, packs):
        order = self.env["purchase.order"].create(
            {
                "partner_id": self.vendor.id,
                "picking_type_id": self.store.receipt_type_id.id,
                "order_line": [
                    Command.create(
                        {
                            "product_id": self.product.id,
                            "uom_id": self.pack.id,
                            "product_qty": packs,
                            "price_unit": 25,
                        }
                    )
                ],
            }
        )
        self.assertIn(self.pack, order.order_line.allowed_uom_ids)
        order.button_confirm()
        self.assertFalse(order.order_line.qty_received)
        move = order.picking_ids.move_ids
        self.assertEqual(move.location_dest_id, self.store.location_id)
        if not move.move_line_ids:
            move.quantity = move.product_uom_qty
        move.move_line_ids.lot_id = self.lot
        move.picked = True
        order.picking_ids.button_validate()
        self.assertEqual(order.order_line.qty_received, packs)

    def test_repeated_receipt_in_loose_units(self):
        self.assertEqual(self.links, self.service._ensure_stores(self.stores.items))
        self.assertFalse(self.snapshot())
        self.receive(2)
        row = self.snapshot()[self.locations[0]]
        self.assertEqual(UUID(row["product_id"]).version, 4)
        self.assertEqual(row["lot_number"], self.lot.name)
        self.assertEqual(row["unit_code"], "{tbl}")
        self.assertEqual(row["odoo_product_id"], self.product.id)
        self.assertTrue(row["expiration_date"])
        self.assertEqual(row["quantity"], "20.000000")
        self.receive(1)
        self.assertEqual(self.snapshot()[self.locations[0]], {**row, "quantity": "30.000000"})
        with self.assertRaises(ValidationError):
            self.lot.name = "Wrong lot"
        self.template._care_sync_knowledge(
            KnowledgeRequest(items=[{**self.definition, "active": False, "revision": 2}]).items
        )
        self.assertEqual(self.snapshot()[self.locations[0]]["quantity"], "0.000000")

    def test_transfers_replay_reverse_and_reservations(self):
        self.receive(2)
        source, target = self.locations
        product_id = self.snapshot()[source]["product_id"]
        self.env.company.care_base_url = "https://care.example.org"
        payload = {
            "facility_id": self.facility,
            "location_id": source,
            "destination_id": target,
            "product_id": product_id,
            "event_id": f"{uuid4()}:transfer",
            "order_id": str(uuid4()),
            "quantity": "3",
        }

        def apply(**overrides):
            return self.events._apply(Movement.model_validate({**payload, **overrides}))

        with self.assertRaises(RequestError):
            apply(destination_id=source)
        with self.assertRaises(CareError):
            apply(destination_id=str(uuid4()))
        with self.assertRaises(CareError):
            self.events._reserve(Transfer.model_validate({**payload, "quantity": "21"}))
        with self.assertRaises(CareError):
            apply()
        request = Transfer.model_validate(payload)
        held = self.events._reserve(request)
        self.assertEqual(held, self.events._reserve(request))
        self.assertEqual(held.move_state, "assigned")
        self.assertFalse(held.move_id.picked)
        self.assertFalse(held.move_id.move_line_ids.picked)
        self.assertEqual(
            held._reservation_response(),
            {
                "event_id": payload["event_id"],
                "move_id": held.move_id.id,
                "state": "assigned",
                "available": "17.000000",
            },
        )
        self.assertEqual(
            self.events._reservations(), [{**payload, "quantity": "3.000000", "move_id": held.move_id.id}]
        )
        self.assertEqual(self.snapshot()[source]["quantity"], "17.000000")
        self.assertEqual(self.snapshot()[target]["quantity"], "0.000000")
        with self.assertRaises(CareError):
            apply(quantity="1")
        event = apply()
        self.assertEqual(held, event)
        self.assertEqual(held.move_state, "done")
        self.assertFalse(self.events._reservations())
        with self.assertRaises(CareError):
            self.events._release(request)
        self.assertEqual(event, apply())
        self.assertIn(payload["order_id"], event.care_url)
        self.assertEqual(event.move_id.move_line_ids.lot_id, self.lot)
        self.assertEqual(event.move_id.location_dest_id, self.destination.location_id)
        rows = self.snapshot()
        self.assertEqual(rows[source]["quantity"], "17.000000")
        self.assertEqual(rows[target]["quantity"], "3.000000")
        self.assertEqual(rows[target]["product_id"], product_id)
        with self.assertRaises(CareError):
            apply(quantity="1")
        reverse = payload["event_id"].replace(":transfer", ":cancel_transfer")
        quants = self.env["stock.quant"]
        quants._update_reserved_quantity(self.product, self.destination.location_id, 1, lot_id=self.lot)
        with self.assertRaises(CareError):
            apply(event_id=reverse)
        quants._update_reserved_quantity(self.product, self.destination.location_id, -1, lot_id=self.lot)
        reversal = apply(event_id=reverse)
        self.assertEqual(reversal, apply(event_id=reverse))
        self.assertEqual(reversal.move_id.origin_returned_move_id, event.move_id)
        self.assertEqual(reversal.movement, "cancel_transfer")
        self.assertEqual(reversal.origin_location_id, self.destination.location_id)
        self.assertEqual(reversal.target_location_id, self.store.location_id)
        self.assertEqual(self.snapshot()[source]["quantity"], "20.000000")
        self.assertEqual(self.snapshot()[target]["quantity"], "0.000000")

    def transfer_request(self, quantity):
        source, target = self.locations
        return Transfer.model_validate(
            {
                "facility_id": self.facility,
                "location_id": source,
                "destination_id": target,
                "product_id": self.snapshot()[source]["product_id"],
                "event_id": f"{uuid4()}:transfer",
                "order_id": str(uuid4()),
                "quantity": str(quantity),
            }
        )

    def test_release_replay_and_suspension(self):
        self.receive(1)
        request = self.transfer_request(4)
        reverse = {
            **request.model_dump(),
            "event_id": request.event_id.replace(":transfer", ":cancel_transfer"),
        }
        with self.assertRaises(RequestError):
            Transfer.model_validate(reverse)
        with self.assertRaises(CareError):
            self.events._release(request)
        self.destination.suspended = True
        with self.assertRaises(CareError):
            self.events._reserve(request)
        self.destination.suspended = False
        held = self.events._reserve(request)
        with self.assertRaises(CareError):
            self.events._apply(Movement.model_validate(reverse))
        for operation in (self.events._reserve, self.events._release, self.events._apply):
            with self.assertRaises(CareError):
                operation(request.model_copy(update={"order_id": uuid4()}))
        self.store.suspended = True
        with self.assertRaises(CareError):
            self.events._apply(request)
        released = self.events._release(request)
        self.assertEqual(held, released)
        self.assertEqual(self.events._release(request), released)
        self.assertEqual(
            released._reservation_response(),
            {
                "event_id": request.event_id,
                "move_id": held.move_id.id,
                "state": "cancel",
            },
        )
        self.assertFalse(self.events._reservations())
        self.store.suspended = False
        self.assertEqual(self.snapshot()[self.locations[0]]["quantity"], "10.000000")
        for operation in (self.events._reserve, self.events._apply):
            with self.assertRaises(CareError):
                operation(request)
        with self.assertRaises(CareError):
            self.events._apply(Movement.model_validate(reverse))

    def test_reserve_only_the_exact_loose_batch(self):
        self.receive(1)
        request = self.transfer_request(7)
        source = self.store.location_id
        quants = self.env["stock.quant"]
        child = self.env["stock.location"].create({"location_id": source.id, "name": "Child shelf"})
        package = self.env["stock.package"].create({})
        other = self.env["stock.lot"].create(
            {
                "product_id": self.product.id,
                "company_id": self.env.company.id,
                "name": "Other lot",
                "expiration_date": self.lot.expiration_date,
            }
        )
        quants._update_available_quantity(self.product, source, 9, lot_id=other)
        quants._update_available_quantity(self.product, child, 9, lot_id=self.lot)
        quants._update_available_quantity(self.product, source, 9, lot_id=self.lot, owner_id=self.vendor)
        quants._update_available_quantity(self.product, source, 9, lot_id=self.lot, package_id=package)
        hold = self.events._reserve(request)
        self.assertEqual(hold._reservation_response()["available"], "3.000000")
        line = hold.move_id.move_line_ids
        self.assertEqual(line.location_id, source)
        self.assertEqual(line.lot_id, self.lot)
        self.assertFalse(line.package_id)
        self.assertFalse(line.owner_id)
        with self.assertRaises(CareError):
            self.events._reserve(request.model_copy(update={"event_id": f"{uuid4()}:transfer"}))
        second = Transfer.model_validate(
            {**request.model_dump(), "event_id": f"{uuid4()}:transfer", "quantity": "3"}
        )
        self.assertEqual(self.events._reserve(second)._reservation_response()["available"], "0.000000")
        self.events._release(request)
        self.assertEqual(self.events._reserve(second)._reservation_response()["available"], "7.000000")
        self.events._apply(second)
        self.assertFalse(self.events._reservations())

    def test_transfer_is_managed_by_care(self):
        self.receive(1)
        request = self.transfer_request(8)
        event = self.events._reserve(request)
        move = event.move_id.with_env(self.env)
        line = move.move_line_ids
        for operation in (
            move._do_unreserve,
            move._action_cancel,
            move._action_done,
            line.unlink,
            line._action_done,
            lambda: move.write({"picked": True}),
            lambda: move.with_context(_care_transfer=True, _care_transfer_move_id=move.id).write(
                {"quantity": 7}
            ),
            lambda: line.write({"quantity": 3}),
            lambda: line.copy({"move_id": move.id}),
            lambda: self.env["stock.quant"]._update_reserved_quantity(
                self.product, self.store.location_id, -1, lot_id=self.lot
            ),
        ):
            with self.subTest(operation=operation), self.assertRaises(ValidationError):
                operation()
        self.assertEqual(self.events._reserve(request), event)
        self.assertEqual(event._reservation_response()["available"], "2.000000")
        self.assertEqual(self.events._apply(request), event)
        with self.assertRaises(ValidationError):
            line.write({"quantity": 2})

    def test_forced_native_move_cannot_consume_held_stock(self):
        self.receive(1)
        request = self.transfer_request(8)
        held = self.events._reserve(request)

        def native_move(quantity):
            values = {
                "company_id": self.env.company.id,
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "location_id": self.store.location_id.id,
                "location_dest_id": self.env.ref("stock.stock_location_customers").id,
                "picked": True,
            }
            move = self.env["stock.move"].create(
                {
                    **values,
                    "product_uom_qty": quantity,
                    "move_line_ids": [
                        Command.create({**values, "quantity": quantity, "lot_id": self.lot.id})
                    ],
                }
            )
            move._action_done()
            return move

        with self.assertRaisesRegex(ValidationError, "reserved for a CARE transfer"):
            native_move(3)
        self.assertEqual(native_move(2).state, "done")
        self.assertEqual(held._reservation_response()["available"], "0.000000")
        self.assertEqual(held.move_state, "assigned")
        self.events._apply(request)
        self.assertEqual(self.snapshot()[self.locations[1]]["quantity"], "8.000000")
