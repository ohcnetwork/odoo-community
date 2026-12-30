from odoo import fields, models


class AccountPayment(models.Model):
    _name = "account.payment"
    _inherit = ["account.payment", "care.billing.link"]
    _care_route = "payments"

    x_care_id = fields.Char(string="CARE payment ID", copy=False, readonly=True)
    location = fields.Many2one(
        "bill.counter", string="CARE counter", copy=False, readonly=True, check_company=True
    )
    cashier = fields.Many2one(
        "res.users", string="CARE cashier", copy=False, readonly=True, check_company=True
    )
    bank_reference = fields.Char(string="CARE payment reference", copy=False, readonly=True)

    _care_payment_unique = models.Constraint(
        "UNIQUE(company_id, x_care_id)", "This CARE payment has already been imported."
    )
