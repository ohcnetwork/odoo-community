from collections import defaultdict

from odoo import api, fields, models


class AccountMove(models.Model):
    _inherit = "account.move"

    discount_summary = fields.Text(compute="_compute_discount_summary")

    @api.depends(
        "move_type",
        "currency_id",
        "invoice_line_ids.discount",
        "invoice_line_ids.discount_group_id.name",
        "invoice_line_ids.price_unit",
        "invoice_line_ids.quantity",
    )
    def _compute_discount_summary(self):
        for move in self:
            totals = defaultdict(float)
            if move.is_invoice():
                for line in move.invoice_line_ids:
                    if line.discount > 0:
                        name = line.discount_group_id.name or self.env._("General")
                        totals[name] += line.price_unit * line.quantity * line.discount / 100
            move.discount_summary = (
                "\n".join(f"{name}: {move.currency_id.format(amount)}" for name, amount in totals.items())
                or False
            )


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    discount_group_id = fields.Many2one(
        "account.discount.group", string="Discount Group", check_company=True, ondelete="restrict"
    )
