from odoo import fields, models


class ResCompany(models.Model):
    _inherit = "res.company"

    care_rounding_id = fields.Many2one(
        "account.cash.rounding", string="CARE invoice rounding", check_company=True
    )


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    care_rounding_id = fields.Many2one(related="company_id.care_rounding_id", readonly=False)
