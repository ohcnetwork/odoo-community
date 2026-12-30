from odoo import api, fields, models
from odoo.exceptions import ValidationError


class ProductTemplate(models.Model):
    _inherit = "product.template"

    x_care_id = fields.Char(string="CARE charge item definition ID", copy=False, readonly=True)
    x_care_facility_id = fields.Char(string="CARE facility ID", copy=False, readonly=True)
    care_slug = fields.Char(string="CARE catalog slug", copy=False, readonly=True)
    care_source_revision = fields.Integer(string="CARE catalog revision", copy=False, readonly=True)
    care_url = fields.Char(string="CARE", compute="_compute_care_url")
    _care_product_unique = models.Constraint(
        "UNIQUE(company_id, x_care_id)", "This CARE charge item definition is already linked."
    )

    @api.depends("company_id.care_base_url", "x_care_facility_id", "care_slug")
    def _compute_care_url(self):
        for record in self:
            record.care_url = (
                record.company_id._care_url(
                    "facility",
                    record.x_care_facility_id,
                    "settings",
                    "charge_item_definitions",
                    record.care_slug,
                )
                if record.company_id
                else False
            )

    @api.model
    def _care_local_values(self, data):
        """Localization add-ons can extend billing product fields."""
        return {}

    @api.model
    def _care_sale_taxes(self, taxes):
        """Resolve existing sales taxes without creating accounts or modifying purchase taxes."""
        result = self.env["account.tax"]
        for tax in taxes:
            match = self.env["account.tax"].search(
                [
                    ("company_id", "=", self.env.company.id),
                    ("type_tax_use", "=", "sale"),
                    ("name", "=", tax.tax_name),
                    ("amount_type", "=", "percent"),
                    ("amount", "=", tax.tax_percentage),
                ],
                limit=2,
            )
            if len(match) != 1 or match in result:
                raise ValidationError(
                    self.env._("Configure a unique sales tax for each CARE tax name and rate.")
                )
            result |= match
        return result
