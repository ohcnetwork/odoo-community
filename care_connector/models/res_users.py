from odoo import fields, models


class ResUsers(models.Model):
    _inherit = "res.users"

    x_care_id = fields.Char(
        string="CARE user ID",
        copy=False,
        groups="base.group_system,care_connector.group_care_integration",
        help="Optional manual link for cashier attribution and staff records. Odoo manages authentication.",
    )
    _care_user_unique = models.Constraint(
        "UNIQUE(x_care_id)", "Another Odoo account is linked to this CARE user."
    )
