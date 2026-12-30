from odoo import fields, models


class AccountPaymentMethodLine(models.Model):
    _inherit = "account.payment.method.line"

    x_care_payment_code = fields.Selection(
        [("card", "Credit card"), ("debit", "Debit card")],
        string="CARE payment code",
        copy=False,
        help="Map one bank payment method per direction and company to each CARE code.",
    )
