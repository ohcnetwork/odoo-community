from odoo import api, fields, models


class ResPartner(models.Model):
    _inherit = "res.partner"

    x_care_id = fields.Char(string="CARE partner ID", copy=False, readonly=True)
    _care_partner_unique = models.Constraint(
        "UNIQUE(company_id, x_care_id)", "This CARE partner is already linked."
    )

    care_url = fields.Char(string="CARE patient", compute="_compute_care_url")

    @api.depends("company_id.care_base_url", "x_care_id", "is_company")
    def _compute_care_url(self):
        # A patient can visit multiple facilities. The staff profile is facility-independent.
        for partner in self:
            partner.care_url = (
                partner.company_id._care_url("patient", partner.x_care_id)
                if partner.company_id and not partner.is_company
                else False
            )

    @api.model
    def _care_local_values(self, data):
        """Localization add-ons can extend partner fields."""
        return {}
