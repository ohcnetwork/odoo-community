from odoo import api, fields, models


class ResPartner(models.Model):
    _inherit = "res.partner"

    x_care_id = fields.Char(string="CARE partner ID", copy=False, readonly=True)
    _care_partner_unique = models.Constraint(
        "UNIQUE(company_id, x_care_id)", "This CARE partner is already linked."
    )

    @api.model
    def _care_local_values(self, data):
        """Localization add-ons can extend partner fields."""
        return {}
