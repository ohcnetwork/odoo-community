from odoo import api, fields, models


class ProductCategory(models.Model):
    _inherit = "product.category"

    x_care_id = fields.Char(string="CARE category ID", copy=False, readonly=True)
    x_care_facility_id = fields.Char(string="CARE facility ID", copy=False, readonly=True)
    care_slug = fields.Char(string="CARE catalog slug", copy=False, readonly=True)
    care_source_revision = fields.Integer(string="CARE catalog revision", copy=False, readonly=True)
    care_url = fields.Char(string="CARE", compute="_compute_care_url")
    care_retired = fields.Boolean(string="Retired in CARE", copy=False, readonly=True)
    _care_category_unique = models.Constraint(
        "UNIQUE(company_id, x_care_id)", "This CARE category is already linked."
    )

    @api.depends("company_id.care_base_url", "x_care_facility_id", "care_slug", "care_retired")
    def _compute_care_url(self):
        for record in self:
            record.care_url = (
                record.company_id._care_url(
                    "facility",
                    record.x_care_facility_id,
                    "settings",
                    "charge_item_definitions",
                    "categories",
                    record.care_slug,
                )
                if record.company_id and not record.care_retired
                else False
            )
