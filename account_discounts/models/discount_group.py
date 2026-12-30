from odoo import fields, models


class AccountDiscountGroup(models.Model):
    _name = "account.discount.group"
    _description = "Discount Group"

    company_id = fields.Many2one("res.company", required=True, default=lambda self: self.env.company)
    name = fields.Char(string="Group Name", required=True)
    x_care_id = fields.Char(string="CARE ID", readonly=True, copy=False)
    _care_discount_unique = models.Constraint(
        "UNIQUE(company_id, x_care_id)", "This CARE discount already exists for this company."
    )
