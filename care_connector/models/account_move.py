from odoo import fields, models


class AccountMove(models.Model):
    _inherit = "account.move"

    x_care_id = fields.Char(string="CARE invoice ID", copy=False, readonly=True)
    care_payload_hash = fields.Char(copy=False, readonly=True)

    _care_invoice_unique = models.Constraint(
        "UNIQUE(company_id, x_care_id)", "This CARE invoice has already been imported."
    )


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    x_care_id = fields.Char(string="CARE charge item ID", copy=False, readonly=True)
    _care_line_unique = models.Constraint(
        "UNIQUE(move_id, x_care_id)", "This charge item already appears on this invoice."
    )
