from odoo import api, models
from odoo.exceptions import ValidationError
from stdnum.in_ import pan


class ResPartner(models.Model):
    _inherit = "res.partner"

    @api.model
    def _care_local_values(self, data):
        values = super()._care_local_values(data)
        if self.env.company.account_fiscal_country_id.code != "IN" or not data.pan:
            return values

        identifier = data.pan.strip().upper()
        if not pan.is_valid(identifier):
            raise ValidationError(self.env._("Invalid PAN on the CARE partner."))
        entities = self.env["l10n_in.pan.entity"]
        entity = entities.search([("name", "=", identifier)], limit=1)
        if not entity:
            entity = entities.create({"name": identifier})
        values["l10n_in_pan_entity_id"] = entity.id
        return values
