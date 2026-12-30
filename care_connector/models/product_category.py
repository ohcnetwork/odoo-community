from odoo import fields, models


class ProductCategory(models.Model):
    _inherit = "product.category"

    x_care_id = fields.Char(string="CARE category ID", copy=False, readonly=True)
    _care_category_unique = models.Constraint(
        "UNIQUE(company_id, x_care_id)", "This CARE category is already linked."
    )
