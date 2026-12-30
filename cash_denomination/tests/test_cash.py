from odoo import fields
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.addons.care_connector.pydantic_models.account_move_payment import AccountMovePaymentApiRequest
from odoo.addons.care_connector.resources.account_move_payment import InvoicePaymentUtility
from odoo.addons.care_connector.resources.cash_session import CashSessionUtility
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged
from odoo.tests.common import new_test_user


@tagged("post_install", "-at_install")
class TestCareCash(AccountTestInvoicingCommon):
    @classmethod
    def get_default_groups(cls):
        return super().get_default_groups() | cls.env.ref("care_connector.group_care_integration")

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.company.care_denomination_values = "1, 10, 0.50"
        cls.counter = cls.env["bill.counter"].create(
            {
                "bill_counter": "Outpatient",
                "company_id": cls.env.company.id,
                "x_care_id": "front",
                "x_care_facility_id": "facility",
            }
        )
        cls.sender, cls.receiver = cls.env["cash.session"].create(
            [
                {
                    "counter_id": cls.counter.id,
                    "external_user_id": user,
                    "external_user_name": user,
                    "opening_balance": amount,
                }
                for user, amount in [("sender", 20), ("recipient", 0)]
            ]
        )

    def _handover(self, amount=10.5, denominations=None):
        return self.env["cash.transfer"].create(
            {
                "from_session_id": self.sender.id,
                "to_session_id": self.receiver.id,
                "amount": amount,
                "denominations": denominations,
                "created_by_ext_id": "sender",
                "created_by_name": "Sender",
            }
        )

    def test_session_uses_company_currency_and_denominations(self):
        result = CashSessionUtility._session_to_dict(self.sender)
        self.assertEqual(result["currency"], self.env.company.currency_id.name)
        self.assertEqual(result["denominations"], [10, 1, 0.5])
        self.env.company.care_denomination_values = False
        self.assertEqual(CashSessionUtility._session_to_dict(self.sender)["denominations"], [])
        with self.assertRaises(ValidationError):
            self.env.company.care_denomination_values = "0.5, 0.50"

    def test_rejects_wrong_denomination_totals_and_unknown_values(self):
        for breakdown in ({"1": 2}, {"10.5": 1}, {"10": 1, "1": -1, "0.50": 3}):
            with self.subTest(breakdown=breakdown), self.assertRaises(ValidationError):
                self._handover(denominations=breakdown)
        self.assertEqual(self.sender.available_balance, 20)

    def test_transfer_reserves_funds_until_resolution(self):
        transfer = self._handover(denominations={"10": 1, "0.50": 1})
        self.assertEqual(self.sender.available_balance, 9.5)
        with self.assertRaises(ValidationError):
            self._handover()
        with self.assertRaises(UserError):
            self.sender.action_close("sender", "Sender")
        with self.assertRaises(ValidationError):
            transfer.action_accept("sender", "Sender")
        transfer.action_accept("recipient", "Recipient")
        self.assertEqual(self.sender.expected_amount, 9.5)
        self.assertEqual(self.receiver.expected_amount, 10.5)
        self.assertFalse(transfer.journal_entry_id)
        with self.assertRaises(ValidationError):
            transfer.action_accept("recipient", "Recipient")
        self.sender.action_close("sender", "Sender")
        self.assertEqual(self.sender.closing_expected, 9.5)
        self.assertEqual(self.sender.difference_status, "open")
        self.assertEqual(self.sender.closing_difference, 0)

    def test_balance_and_transfer_cannot_be_edited_directly(self):
        transfer = self._handover()
        with self.assertRaises(ValidationError):
            transfer.write({"status": "accepted"})
        transfer.action_cancel("sender", "Sender")
        with self.assertRaises(ValidationError):
            self.sender.write({"opening_balance": 1000})
        self.sender.action_close("sender", "Sender")
        self.sender.write({"difference_note": "Review started"})
        with self.assertRaises(ValidationError):
            self.sender.write({"closing_expected": 0})
        self.assertEqual(self.sender.closing_expected, 20)

    def _recipient_at_counter(self, counter):
        return self.env["cash.session"].create(
            {
                "counter_id": counter.id,
                "external_user_id": "recipient",
                "external_user_name": "Recipient",
            }
        )

    def test_other_facility_does_not_receive_cash(self):
        counter = self.env["bill.counter"].create(
            {
                "bill_counter": "Other facility",
                "x_care_id": "other",
                "x_care_facility_id": "another-facility",
            }
        )
        self.receiver = self._recipient_at_counter(counter)
        with self.assertRaises(ValidationError):
            self._handover()
        self.assertEqual(self.receiver.expected_amount, 0)

    def test_cash_payment_updates_only_the_owning_session_once(self):
        self.company_data["default_journal_cash"].x_care_journal_code = "cash"
        data = AccountMovePaymentApiRequest(
            x_care_id="receipt",
            amount=5,
            journal_input="cash",
            payment_date=fields.Date.today(),
            payment_mode="receive",
            partner_data={"x_care_id": "patient", "partner_type": "person", "name": "Example"},
            counter_data={
                "x_care_id": self.counter.x_care_id,
                "cashier_id": self.sender.external_user_id,
                "counter_name": self.counter.bill_counter,
                "facility_external_id": self.counter.x_care_facility_id,
            },
        )
        payment = InvoicePaymentUtility.get_or_create_invoice_payment(self.env, data)
        self.assertEqual(payment, InvoicePaymentUtility.get_or_create_invoice_payment(self.env, data))
        self.assertEqual(payment.cash_session_id, self.sender)
        self.assertEqual(self.sender.expected_amount, 25)
        self.assertEqual(self.receiver.expected_amount, 0)

    def test_main_cash_handover_posts_once(self):
        company = self.env.company
        company.counter_cash_journal_id = self.company_data["default_journal_cash"]
        company.main_cash_journal_id = self.env["account.journal"].create(
            {
                "name": "Main cash",
                "type": "cash",
                "code": "MAIN",
            }
        )
        counter = self.env["bill.counter"].create(
            {
                "bill_counter": "Main cash",
                "x_care_id": "main",
                "x_care_facility_id": self.counter.x_care_facility_id,
                "is_main_cash": True,
            }
        )
        self.receiver = self._recipient_at_counter(counter)
        transfer = self._handover()
        transfer.action_accept("recipient", "Recipient")
        move = transfer.journal_entry_id
        self.assertEqual(move.state, "posted")
        debit = move.line_ids.filtered("debit")
        self.assertEqual(debit.account_id, company.main_cash_journal_id.default_account_id)
        self.assertEqual(debit.debit, 10.5)
        with self.assertRaises(ValidationError):
            transfer.action_accept("recipient", "Recipient")
        self.assertEqual(transfer.journal_entry_id, move)

    def test_internal_staff_cannot_read_sessions_or_transfer_cash(self):
        user = new_test_user(self.env, login="staff", groups="base.group_user")
        with self.assertRaises(AccessError):
            self.sender.with_user(user).read(["expected_amount"])
        with self.assertRaises(AccessError):
            self.env["cash.transfer"].with_user(user).create(
                {
                    "from_session_id": self.sender.id,
                    "to_session_id": self.receiver.id,
                    "amount": 10,
                    "created_by_ext_id": "sender",
                    "created_by_name": "Sender",
                }
            )
        self.assertEqual(self.sender.available_balance, 20)
