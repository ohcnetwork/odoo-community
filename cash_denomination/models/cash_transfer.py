from collections import defaultdict
from decimal import Decimal, InvalidOperation

from odoo import Command, api, fields, models
from odoo.exceptions import ValidationError


class CashTransfer(models.Model):
    _name = "cash.transfer"
    _description = "Cash Transfer"
    _order = "created_at desc"
    _check_company_auto = True

    from_session_id = fields.Many2one("cash.session", required=True, index=True, ondelete="restrict")
    to_session_id = fields.Many2one(
        "cash.session", required=True, index=True, ondelete="restrict", check_company=True
    )
    company_id = fields.Many2one(related="from_session_id.company_id", store=True, index=True)
    currency_id = fields.Many2one(related="company_id.currency_id")
    amount = fields.Monetary(required=True)
    denominations = fields.Json()
    status = fields.Selection(
        [
            ("pending", "Pending"),
            ("accepted", "Accepted"),
            ("rejected", "Rejected"),
            ("cancelled", "Cancelled"),
        ],
        default="pending",
        required=True,
        index=True,
    )
    created_by_ext_id = fields.Char(string="Created By ID", required=True)
    created_by_name = fields.Char(string="Created By", required=True)
    created_at = fields.Datetime(default=fields.Datetime.now, required=True)
    resolved_by_ext_id = fields.Char(string="Resolved By ID")
    resolved_by_name = fields.Char(string="Resolved By")
    resolved_at = fields.Datetime()
    reject_reason = fields.Text()
    journal_entry_id = fields.Many2one("account.move", readonly=True, check_company=True, ondelete="restrict")

    from_user_name = fields.Char(related="from_session_id.external_user_name", string="From User", store=True)
    from_counter_name = fields.Char(
        related="from_session_id.counter_id.bill_counter", string="From Counter", store=True
    )
    to_user_name = fields.Char(related="to_session_id.external_user_name", string="To User", store=True)
    to_counter_name = fields.Char(
        related="to_session_id.counter_id.bill_counter", string="To Counter", store=True
    )

    def write(self, values):
        raise ValidationError(self.env._("Use the CARE handover actions to resolve a transfer."))

    @api.model_create_multi
    def create(self, vals_list):
        reserved = defaultdict(Decimal)
        for vals in vals_list:
            sender = self.env["cash.session"].browse(vals["from_session_id"])
            receiver = self.env["cash.session"].browse(vals["to_session_id"])
            (sender | receiver)._lock_for_balance_change()
            if (
                sender.company_id != receiver.company_id
                or sender.counter_id.x_care_facility_id != receiver.counter_id.x_care_facility_id
                or sender.external_user_id != vals.get("created_by_ext_id")
                or sender.external_user_id == receiver.external_user_id
                or vals.get("status", "pending") != "pending"
            ):
                raise ValidationError(self.env._("Choose another cashier in the same facility."))

            amount = Decimal(str(vals["amount"]))
            if not amount.is_finite() or amount <= 0 or amount % Decimal(str(sender.currency_id.rounding)):
                raise ValidationError(self.env._("Enter a positive transfer amount in the company currency."))
            reserved[sender.id] += amount
            if sender.currency_id.compare_amounts(float(reserved[sender.id]), sender.available_balance) > 0:
                raise ValidationError(self.env._("Transfer exceeds the available balance."))
            if vals.get("denominations"):
                self._check_denominations(sender.company_id, vals["denominations"], amount)
        return super().create(vals_list)

    @api.model
    def _check_denominations(self, company, breakdown, amount):
        allowed = {Decimal(str(value)) for value in company.care_cash_denominations or []}
        counts = {}
        try:
            for key, count in breakdown.items():
                value = Decimal(key)
                if value not in allowed or value in counts or type(count) is not int or count <= 0:
                    raise ValidationError(
                        self.env._("Use configured denominations and positive whole counts.")
                    )
                counts[value] = count
        except (InvalidOperation, TypeError, AttributeError) as exc:
            raise ValidationError(self.env._("Invalid denomination breakdown.")) from exc
        if sum(value * count for value, count in counts.items()) != amount:
            raise ValidationError(self.env._("The denomination total must equal the transfer amount."))

    def _resolve(self, status, user_id, name, reason=None):
        self.ensure_one()
        self.check_access("write")
        if not self.try_lock_for_update() or self.status != "pending":
            raise ValidationError(self.env._("Only pending transfers can be resolved."))
        actor = self.from_session_id if status == "cancelled" else self.to_session_id
        if actor.external_user_id != user_id:
            raise ValidationError(self.env._("Only the assigned cashier can resolve this transfer."))
        (self.from_session_id | self.to_session_id)._lock_for_balance_change()
        values = {
            "status": status,
            "resolved_by_ext_id": user_id,
            "resolved_by_name": name,
            "resolved_at": fields.Datetime.now(),
            "reject_reason": reason,
        }
        if (
            status == "accepted"
            and self.from_session_id.counter_id.is_main_cash != self.to_session_id.counter_id.is_main_cash
        ):
            values["journal_entry_id"] = self._post_handover().id
        super().write(values)
        return True

    def _post_handover(self):
        company = self.company_id
        company._check_care_cash_journals()
        counter, main = company.counter_cash_journal_id, company.main_cash_journal_id
        if not counter.default_account_id or not main.default_account_id:
            raise ValidationError(self.env._("Configure both cash journals and their accounts first."))
        source, destination = (
            (main, counter) if self.from_session_id.counter_id.is_main_cash else (counter, main)
        )
        label = self.env._(
            "Cash handover from %(sender)s to %(receiver)s",
            sender=self.from_counter_name,
            receiver=self.to_counter_name,
        )
        move = (
            self.env["account.move"]
            .with_company(company)
            .create(
                {
                    "journal_id": destination.id,
                    "ref": label,
                    "date": fields.Date.context_today(self),
                    "line_ids": [
                        Command.create(
                            {
                                "account_id": destination.default_account_id.id,
                                "name": label,
                                "debit": self.amount,
                            }
                        ),
                        Command.create(
                            {"account_id": source.default_account_id.id, "name": label, "credit": self.amount}
                        ),
                    ],
                }
            )
        )
        move.action_post()
        return move

    @api.private
    def action_accept(self, resolved_by_ext_id, resolved_by_name):
        return self._resolve("accepted", resolved_by_ext_id, resolved_by_name)

    @api.private
    def action_reject(self, resolved_by_ext_id, resolved_by_name, reason=None):
        return self._resolve("rejected", resolved_by_ext_id, resolved_by_name, reason)

    @api.private
    def action_cancel(self, cancelled_by_ext_id, cancelled_by_name, reason=None):
        return self._resolve("cancelled", cancelled_by_ext_id, cancelled_by_name, reason)

    def action_view_journal_entry(self):
        self.ensure_one()
        if not self.journal_entry_id:
            raise ValidationError(self.env._("This transfer has no journal entry."))
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Journal Entry"),
            "res_model": "account.move",
            "res_id": self.journal_entry_id.id,
            "view_mode": "form",
            "target": "current",
        }
