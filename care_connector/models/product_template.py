from odoo import api, fields, models
from odoo.exceptions import ValidationError


class ProductTemplate(models.Model):
    _inherit = "product.template"

    x_care_id = fields.Char(string="CARE charge item definition ID", copy=False, readonly=True)
    _care_product_unique = models.Constraint(
        "UNIQUE(company_id, x_care_id)", "This CARE charge item definition is already linked."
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
