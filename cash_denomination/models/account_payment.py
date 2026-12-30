from odoo import api, fields, models
from odoo.exceptions import ValidationError


class AccountPayment(models.Model):
    _inherit = "account.payment"

    cash_session_id = fields.Many2one(
        "cash.session",
        string="Cash Session",
        index=True,
        check_company=True,
        ondelete="restrict",
        copy=False,
        readonly=True,
    )

    @api.constrains("cash_session_id", "currency_id", "journal_id", "location")
    def _check_care_cash_session(self):
        for payment in self.filtered("cash_session_id"):
            session = payment.cash_session_id
            if (
                session.status != "open"
                or session.company_id != payment.company_id
                or session.currency_id != payment.currency_id
                or payment.journal_id.type != "cash"
                or payment.location != session.counter_id
            ):
                raise ValidationError(
                    self.env._("Choose an open cash session for this counter and currency.")
                )
            session._lock_for_balance_change()
