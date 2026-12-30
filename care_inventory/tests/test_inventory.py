from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from pydantic import ValidationError as RequestError

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.orm.models import get_public_method
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user

from odoo.addons.care_connector.authentication.authenticate_user import CareError
from ..controllers import Movement, Reservation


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

    def post_dispense(self, **overrides):
        request = self.movement(**overrides)
        held = self.service._reserve(request)
        posted = self.service._apply(request)
        self.assertEqual(held, posted)
        return posted

    def assert_available(self, amount):
        rows = self.batch.with_user(self.user)._snapshot()
        (row,) = [r for r in rows if r["product_id"] == self.batch.product_uuid]
        self.assertEqual(row["quantity"], f"{amount:.6f}")
        self.assertEqual(row["lot_number"], self.lot.name)
        self.assertTrue(row["expiration_date"].endswith("+00:00"))

    def test_issue_replay_and_cancellation(self):
        self.assert_available(10)
        move = self.post_dispense().move_id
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
        self.post_dispense()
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
        issue = self.post_dispense().with_user(self.user)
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
        issue = self.post_dispense()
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
            self.service._reserve(self.movement(facility_id=str(uuid4())))
        self.store.suspended = True
        self.assert_available(0)
        self.store.suspended = False
        self.lot.expiration_date = fields.Datetime.now() - timedelta(days=1)
        self.assert_available(0)
        with self.assertRaises(CareError):
            self.service._reserve(self.movement())

    def test_reservations_and_other_lots(self):
        other = self.lot.copy({"name": "Lot B"})
        self.env["stock.quant"]._update_available_quantity(self.product, self.location, 10, lot_id=other)
        self.env["stock.quant"]._update_reserved_quantity(self.product, self.location, 8, lot_id=self.lot)
        self.assert_available(2)
        with self.assertRaises(CareError):
            self.service._reserve(self.movement())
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
        self.post_dispense(product_id=batch.product_uuid)
        self.assertEqual(row()["quantity"], "0.000000")
        self.assert_available(10)

    def test_reserved_units_survive_a_dispense(self):
        self.env["stock.quant"]._update_reserved_quantity(self.product, self.location, 7, lot_id=self.lot)
        self.post_dispense()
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

    def test_patient_reservation_lifecycle(self):
        request = Reservation.model_validate(self.movement().model_dump())
        with self.assertRaises(CareError):
            self.service._apply(request)
        with self.assertRaises(CareError):
            self.service._release(request)
        held = self.service._reserve(request)
        self.assertEqual(self.service._reserve(request), held)
        self.assertEqual(held.move_state, "assigned")
        self.assertFalse(held.move_id.picked)
        self.assertFalse(held.move_id.move_line_ids.picked)
        self.assertEqual(held.move_id.move_line_ids.lot_id, self.lot)
        self.assertEqual(held.move_id.location_dest_id, self.env.ref("stock.stock_location_customers"))
        self.assert_available(7)
        expected = {"move_id": held.move_id.id, "event_id": request.event_id}
        self.assertEqual(
            held._reservation_response(),
            {
                **expected,
                "state": "assigned",
                "available": "7.000000",
            },
        )
        self.assertEqual(
            self.service._reservations(),
            [
                {
                    **expected,
                    "dispense_id": self.dispense_id,
                    "facility_id": self.store.facility_uuid,
                    "location_id": self.store.location_uuid,
                    "product_id": self.batch.product_uuid,
                    "quantity": "3.000000",
                }
            ],
        )
        for operation in (self.service._reserve, self.service._apply, self.service._release):
            with self.assertRaises(CareError):
                operation(self.movement(quantity="2"))
        for action in ("return", "cancel"):
            with self.assertRaises(CareError):
                self.service._apply(self.movement(action))
        self.assertEqual(self.service._apply(request), held)
        self.assertEqual(self.service._apply(request)._reservation_response(), {**expected, "state": "done"})
        self.assertFalse(self.service._reservations())
        self.assert_available(7)
        with self.assertRaises(CareError):
            self.service._release(request)
        with self.assertRaises(CareError):
            self.service._reserve(request)

    def test_patient_handover_rechecks_stock_and_releases_once(self):
        request = self.movement()
        held = self.service._reserve(request)
        self.store.suspended = True
        for operation in (self.service._reserve, self.service._apply):
            with self.assertRaises(CareError):
                operation(request)
        self.store.suspended = False
        self.lot.removal_date = fields.Datetime.now() - timedelta(days=1)
        for operation in (self.service._reserve, self.service._apply):
            with self.assertRaises(CareError):
                operation(request)
        self.assertEqual(held.move_state, "assigned")
        self.assert_available(0)
        released = self.service._release(request)
        self.assertEqual(released, held)
        self.assertEqual(
            released._reservation_response(),
            {
                "event_id": request.event_id,
                "move_id": held.move_id.id,
                "state": "cancel",
            },
        )
        self.assertEqual(self.service._release(request), released)
        self.assertFalse(self.service._reservations())
        self.lot.removal_date = self.lot.expiration_date
        self.assert_available(10)
        for operation in (self.service._reserve, self.service._apply):
            with self.assertRaises(CareError):
                operation(request)
        for action in ("return", "cancel"):
            with self.assertRaises(CareError):
                self.service._apply(self.movement(action))

    def recovery(self, held):
        manager = new_test_user(self.env, login="care-handover-manager", groups="stock.group_stock_manager")
        return self.env["care.stock.event"].with_user(manager), {
            "event_id": held.event_id,
            "move_id": held.move_id.id,
            "quantity": 3,
            "reason": "INC-123: verified handover before lot expiry",
        }

    def test_recovery_after_expiry_keeps_the_native_move_and_audit(self):
        request = self.movement()
        held = self.service._reserve(request)
        manager, args = self.recovery(held)
        stock = self.env["stock.quant"]._care_loose_stock(self.product, self.location, self.lot)
        self.assertEqual((stock.quantity, stock.reserved_quantity), (10, 3))
        with self.assertRaises(ValidationError):
            manager._recover_handover(**args)
        self.lot.expiration_date = fields.Datetime.now() - timedelta(days=1)
        for operation in (self.service._reserve, self.service._apply):
            with self.assertRaises(CareError):
                operation(request)
        before = fields.Datetime.now()
        event = manager._recover_handover(**args)
        self.assertEqual(event, held)
        self.assertEqual(event.move_id.id, args["move_id"])
        self.assertEqual(event.move_state, "done")
        self.assertEqual(event.move_id.move_line_ids.lot_id, self.lot)
        self.assertEqual(event.handover_recovered_by_id, manager.env.user)
        self.assertGreaterEqual(event.handover_recovered_at, before)
        self.assertEqual(event.handover_recovery_reason, args["reason"])
        self.assertFalse(self.service._reservations())
        self.assertEqual((stock.quantity, stock.reserved_quantity), (7, 0))
        with self.assertRaises(ValidationError):
            manager._recover_handover(**{**args, "reason": "Repeat"})
        with self.assertRaises(AccessError):
            event.write({"handover_recovery_reason": "Edited"})
        self.assertEqual(self.service._apply(request), event)
        self.assertEqual(event.handover_recovery_reason, args["reason"])
        self.assertEqual((stock.quantity, stock.reserved_quantity), (7, 0))
        self.assert_available(0)
        reversal = self.service._apply(self.movement("cancel"))
        self.assertEqual(reversal.move_id.origin_returned_move_id, event.move_id)
        self.assertEqual((stock.quantity, stock.reserved_quantity), (10, 0))
        self.assert_available(0)

    def test_recovery_rejects_rpc_service_users_mismatches_and_released_stock(self):
        request = self.movement()
        held = self.service._reserve(request)
        manager, args = self.recovery(held)
        self.batch.suspended = True
        with self.assertRaises(AccessError):
            get_public_method(manager, "_recover_handover")
        for unauthorized in (manager.sudo(), self.service):
            with self.assertRaises(AccessError):
                unauthorized._recover_handover(**args)
        self.user.group_ids += self.env.ref("stock.group_stock_manager")
        with self.assertRaises(AccessError):
            self.service._recover_handover(**args)
        for changes in (
            {"event_id": f"{uuid4()}:dispense"},
            {"event_id": f"{self.dispense_id}:transfer"},
            {"move_id": args["move_id"] + 1},
            {"quantity": 4},
            {"quantity": 3.5},
            {"reason": "  "},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                manager._recover_handover(**{**args, **changes})
        self.assertEqual(held.move_state, "assigned")
        self.service._release(request)
        with self.assertRaises(ValidationError):
            manager._recover_handover(**args)
        self.assertEqual(held.move_state, "cancel")
        self.assertFalse(held.with_env(manager.env).handover_recovered_at)

    def test_recovery_rolls_back_stock_if_audit_fails(self):
        request = self.movement()
        held = self.service._reserve(request)
        manager, args = self.recovery(held)
        self.store.suspended = True
        with patch.object(type(manager), "write", side_effect=RuntimeError("audit failed")):
            with self.assertRaisesRegex(RuntimeError, "audit failed"):
                manager._recover_handover(**args)
        self.assertEqual(held.move_state, "assigned")
        self.assertFalse(held.with_env(manager.env).handover_recovered_at)
        stock = self.env["stock.quant"]._care_loose_stock(self.product, self.location, self.lot)
        self.assertEqual((stock.quantity, stock.reserved_quantity), (10, 3))
        self.assertEqual(manager._recover_handover(**args).move_state, "done")
        self.assertEqual((stock.quantity, stock.reserved_quantity), (7, 0))

    def test_patient_holds_protected_and_compete_with_other_patients(self):
        request = self.movement(quantity="7")
        held = self.service._reserve(request)
        move = held.move_id.with_env(self.env)
        line = move.move_line_ids
        stock = self.env["stock.quant"]._care_loose_stock(self.product, self.location, self.lot)
        self.assertEqual(stock.quantity, 10)
        self.assertEqual(stock.reserved_quantity, 7)
        for change in (
            move._do_unreserve,
            move._action_done,
            move._action_cancel,
            lambda: move.write({"picked": True}),
            line.unlink,
            lambda: line.write({"quantity": 1}),
            lambda: stock.write({"quantity": 6}),
            lambda: self.env["stock.quant"]._update_reserved_quantity(
                self.product, self.location, -1, lot_id=self.lot
            ),
        ):
            with self.subTest(operation=change), self.assertRaises(ValidationError):
                change()
        other_id = str(uuid4())
        with self.assertRaises(CareError):
            self.service._reserve(self.movement(source=other_id, dispense_id=other_id, quantity="4"))
        other = self.movement(source=other_id, dispense_id=other_id, quantity="3")
        second = self.service._reserve(other)
        self.assertEqual(self.service._reserve(request)._reservation_response()["available"], "0.000000")
        self.assertEqual(self.service._apply(request), held)
        self.assert_available(0)
        self.assertEqual(stock.quantity, 3)
        self.assertEqual(stock.reserved_quantity, 3)
        self.assertEqual(self.service._release(other), second)
        self.assert_available(3)
        self.assertEqual(stock.reserved_quantity, 0)
        with self.assertRaises(ValidationError):
            line.write({"quantity": 2})

    def test_legacy_posted_dispense_replay_and_reversal(self):
        # Before 20.0.2.3.0 the service posted a move directly and then wrote its ledger link.
        request = self.movement()
        original = self.service._move(self.batch, self.store, request, True, self.env["stock.move"])
        self.env["care.stock.event"].create(
            {
                "company_id": self.env.company.id,
                "event_id": request.event_id,
                "dispense_uuid": self.dispense_id,
                "store_id": self.store.id,
                "batch_id": self.batch.id,
                "move_id": original.id,
                "quantity": 3,
            }
        )
        self.assertFalse(self.service._reservations())
        self.assertEqual(self.service._apply(request).move_id, original)
        self.assert_available(7)
        token = str(uuid4())
        self.service._apply(self.movement("return", "1", token))
        self.assert_available(8)
        self.service._apply(self.movement("cancel_return", "1", token))
        self.assert_available(7)
        restored = self.service._apply(self.movement("cancel"))
        self.assertEqual(restored.move_id.origin_returned_move_id, original)
        self.assert_available(10)
        self.assertEqual(self.service._apply(request).move_id, original)
        self.assert_available(10)

    def test_reservation_wire_contract_excludes_return_events(self):
        for action in ("cancel", "return", "cancel_return"):
            with self.assertRaises(RequestError):
                Reservation.model_validate(self.movement(action).model_dump())
        with self.assertRaises(RequestError):
            Reservation.model_validate({**self.movement().model_dump(), "dispense_id": uuid4()})

    def test_native_valuation_respects_the_dispense_quantity(self):
        request = self.movement()
        held = self.service._reserve(request)
        move = held.move_id.with_env(self.env)
        with self.assertRaises(ValidationError):
            move.write({"value": 1})
        self.service._apply(request)
        self.assertTrue(move.is_out)
        move._set_value()
        with self.assertRaises(ValidationError):
            move.write({"value": 1, "quantity": 2})
        self.assertEqual(move.quantity, 3)
        self.assert_available(7)
