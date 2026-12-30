from odoo import api, fields, models
from odoo.exceptions import ValidationError


class AccountPaymentMethodLine(models.Model):
    _inherit = "account.payment.method.line"

    x_care_payment_code = fields.Selection(selection_add=[("upi", "UPI")], ondelete={"upi": "set null"})

    @api.constrains("journal_id", "x_care_payment_code")
    def _check_care_upi_journal(self):
        for line in self:
            if line.x_care_payment_code != "upi" or not line.journal_id:
                continue
            if line.company_id.account_fiscal_country_id.code != "IN" or line.journal_id.type != "bank":
                raise ValidationError(self.env._("CARE UPI requires an Indian company's bank journal."))
