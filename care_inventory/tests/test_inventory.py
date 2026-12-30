from datetime import timedelta
from uuid import uuid4

from pydantic import ValidationError as RequestError

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, tagged

from odoo.addons.care_connector.authentication.authenticate_user import CareError
from ..controllers import Movement


@tagged("post_install", "-at_install")
class TestDispensing(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.location = (
            cls.env["stock.warehouse"].search([("company_id", "=", cls.env.company.id)], limit=1).lot_stock_id
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "Tablet",
                "is_storable": True,
                "tracking": "lot",
                "use_expiration_date": True,
            }
        )
        cls.lot = cls.env["stock.lot"].create(
            {
                "name": "Lot A",
                "product_id": cls.product.id,
                "company_id": cls.env.company.id,
                "expiration_date": fields.Datetime.now() + timedelta(days=20),
            }
        )
        cls.store = cls.env["care.stock.location"].create(
            {
                "location_id": cls.location.id,
                "facility_uuid": str(uuid4()),
                "location_uuid": str(uuid4()),
            }
        )
        cls.batch = cls.env["care.stock.batch"].create(
            {
                "product_id": cls.product.id,
                "lot_id": cls.lot.id,
                "product_uuid": str(uuid4()),
                "facility_uuid": cls.store.facility_uuid,
                "store_ids": [Command.link(cls.store.id)],
            }
        )
        cls.user = cls.env["res.users"].create(
            {
                "login": "care-stock-test",
                "name": "CARE",
                "group_ids": [
                    Command.set(
                        [
                            cls.env.ref(xml_id).id
                            for xml_id in (
                                "base.group_user",
                                "stock.group_stock_user",
                                "care_connector.group_care_integration",
                            )
                        ]
                    )
                ],
            }
        )
        cls.service = cls.env["care.stock.event"].with_user(cls.user)
        cls.dispense_id = str(uuid4())
        cls.env["stock.quant"]._update_available_quantity(cls.product, cls.location, 10, lot_id=cls.lot)

    def movement(self, action="dispense", quantity="3.000000", source=None, **overrides):
        values = {
            "event_id": f"{source or self.dispense_id}:{action}",
            "dispense_id": self.dispense_id,
            "location_id": self.store.location_uuid,
            "facility_id": self.store.facility_uuid,
            "product_id": self.batch.product_uuid,
            "quantity": quantity,
        }
        return Movement.model_validate({**values, **overrides})

    def assert_available(self, amount):
        rows = self.batch.with_user(self.user)._snapshot()
        (row,) = [r for r in rows if r["product_id"] == self.batch.product_uuid]
        self.assertEqual(row["quantity"], f"{amount:.6f}")
        self.assertEqual(row["lot_number"], self.lot.name)
        self.assertTrue(row["expiration_date"].endswith("+00:00"))

    def test_issue_replay_and_cancellation(self):
        self.assert_available(10)
        move = self.service._apply(self.movement()).move_id
        self.assertEqual(move.state, "done")
        self.assertEqual(move.move_line_ids.lot_id, self.lot)
        self.assertEqual(self.service._apply(self.movement()).move_id, move)
        self.assert_available(7)
        with self.assertRaises(CareError):
            self.service._apply(self.movement(quantity="4"))
        cancel = self.service._apply(self.movement("cancel"))
        self.assertEqual(cancel.move_id.origin_returned_move_id, move)
        self.assert_available(10)
        with self.assertRaises(CareError):
            self.service._apply(self.movement("return", "1", str(uuid4())))

    def test_partial_returns(self):
        self.service._apply(self.movement())
        token = str(uuid4())
        self.service._apply(self.movement("return", "2", token))
        self.assert_available(9)
        with self.assertRaises(CareError):
            self.service._apply(self.movement("return", "2", str(uuid4())))
        with self.assertRaises(CareError):
            self.service._apply(self.movement("cancel"))
        with self.assertRaises(CareError):
            self.service._apply(self.movement("cancel_return", "1", token))
        self.service._apply(self.movement("cancel_return", "2", token))
        self.assert_available(7)

    def test_care_links_follow_the_company_and_ledger(self):
        company = self.store.company_id
        company.care_base_url = False
        issue = self.service._apply(self.movement()).with_user(self.user)
        self.assertFalse(issue.care_url)
        self.assertFalse(issue.move_id.care_url)
        self.assertFalse(issue.store_id.care_url)
        self.assertFalse(issue.batch_id.care_url)

        company.care_base_url = "https://care.example.org/app/"
        facility = f"https://care.example.org/app/facility/{self.store.facility_uuid}"
        location = f"{facility}/locations/{self.store.location_uuid}"
        dispense = f"{facility}/medication_dispense/redirect/{self.dispense_id}"
        self.assertEqual(issue.store_id.care_url, f"{location}/inventory/summary")
        self.assertEqual(issue.batch_id.care_url, f"{facility}/settings/product/{self.batch.product_uuid}")
        self.assertEqual(issue.care_url, dispense)
        self.assertEqual(issue.move_id.care_url, dispense)
        self.assertEqual(self.service._apply(self.movement("cancel")).care_url, dispense)
        # A reference alone cannot turn an unrelated Odoo movement into a CARE link.
        unrelated = issue.move_id.copy({"origin": issue.move_id.origin})
        self.assertFalse(unrelated.care_url)
        company.care_base_url = False
        self.assertFalse(issue.move_id.care_url)

    def test_return_links_and_replay(self):
        self.env.company.care_base_url = "https://care.example.org"
        issue = self.service._apply(self.movement())
        order, source = str(uuid4()), str(uuid4())
        payload = self.movement("return", "1", source, return_order_id=order)
        event = self.service._apply(payload).with_user(self.user)
        expected = (
            f"https://care.example.org/facility/{self.store.facility_uuid}"
            f"/locations/{self.store.location_uuid}/medication_return/order/{order}"
        )
        self.assertEqual(event.care_url, expected)
        self.assertEqual(event.move_id.care_url, expected)
        self.assertEqual(event.care_dispense_url, issue.care_url)
        self.assertEqual(self.service._apply(payload), event)
        self.assertEqual(self.service._apply(self.movement("return", "1", source)), event)
        with self.assertRaises(CareError):
            self.service._apply(self.movement("return", "1", source, return_order_id=uuid4()))
        with self.assertRaises(CareError):
            self.service._apply(self.movement("cancel_return", "1", source, return_order_id=uuid4()))
        reversal = self.service._apply(self.movement("cancel_return", "1", source))
        self.assertEqual(reversal.care_url, expected)
        legacy = self.service._apply(self.movement("return", "1", str(uuid4())))
        self.assertEqual(legacy.care_url, issue.care_url)
        with self.assertRaises(RequestError):
            self.movement(return_order_id=order)
        with self.assertRaises(RequestError):
            self.movement("return", "1", source, return_order_id="https://other.example.org")

    def test_expired_suspended_and_wrong_facility(self):
        with self.assertRaises(CareError):
            self.service._apply(self.movement(facility_id=str(uuid4())))
        self.store.suspended = True
        self.assert_available(0)
        self.store.suspended = False
        self.lot.expiration_date = fields.Datetime.now() - timedelta(days=1)
        self.assert_available(0)
        with self.assertRaises(CareError):
            self.service._apply(self.movement())

    def test_reservations_and_other_lots(self):
        other = self.lot.copy({"name": "Lot B"})
        self.env["stock.quant"]._update_available_quantity(self.product, self.location, 10, lot_id=other)
        self.env["stock.quant"]._update_reserved_quantity(self.product, self.location, 8, lot_id=self.lot)
        self.assert_available(2)
        with self.assertRaises(CareError):
            self.service._apply(self.movement())
        self.assert_available(2)

    def test_invalid_mapping_and_rights(self):
        with self.assertRaises(AccessError):
            self.batch.with_user(self.user).write({"suspended": True})
        with self.assertRaises(ValidationError):
            self.batch.write({"product_uuid": str(uuid4())})
        with self.assertRaises(AccessError):
            self.service.create({})
        for value in ("-1", "0", "0.99", "NaN"):
            with self.assertRaises(RequestError):
                self.movement(quantity=value)

    def test_untracked_stock_and_zero_balance(self):
        tablet = self.env["product.product"].create({"name": "Untracked", "is_storable": True})
        batch = self.env["care.stock.batch"].create(
            {
                "product_id": tablet.id,
                "product_uuid": str(uuid4()),
                "facility_uuid": self.store.facility_uuid,
                "store_ids": [Command.link(self.store.id)],
            }
        )
        self.env["stock.quant"]._update_available_quantity(tablet, self.location, 3)

        def row():
            return next(
                item
                for item in batch.with_user(self.user)._snapshot()
                if item["product_id"] == batch.product_uuid
            )

        self.assertEqual(row()["quantity"], "3.000000")
        self.assertIsNone(row()["lot_number"])
        self.assertIsNone(row()["expiration_date"])
        self.service._apply(self.movement(product_id=batch.product_uuid))
        self.assertEqual(row()["quantity"], "0.000000")
        self.assert_available(10)

    def test_reserved_units_survive_a_dispense(self):
        self.env["stock.quant"]._update_reserved_quantity(self.product, self.location, 7, lot_id=self.lot)
        self.service._apply(self.movement())
        self.assert_available(0)
        reserved = (
            self.env["stock.quant"]
            .search([("location_id", "=", self.location.id), ("lot_id", "=", self.lot.id)])
            .mapped("reserved_quantity")
        )
        self.assertEqual(sum(reserved), 7)

    def test_new_lots_can_be_reviewed_before_mapping(self):
        fresh = self.lot.copy({"name": "New shipment"})
        self.env["stock.quant"]._update_available_quantity(self.product, self.location, 10, lot_id=fresh)
        with self.assertRaises(AccessError):
            self.store.with_user(self.user).action_unmapped_stock()
        action = self.env["care.stock.location"].action_unmapped_stock()
        stock = self.env["stock.quant"].search(action["domain"])
        self.assertEqual(stock.lot_id, fresh)
        defaults = stock.action_care_mapping()["context"]
        self.assertEqual(defaults["default_store_ids"], self.store.ids)
        self.assertEqual(defaults["default_lot_id"], fresh.id)
        self.assertEqual(defaults["default_product_id"], self.product.id)
        self.assert_available(10)
