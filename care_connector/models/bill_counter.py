from odoo import fields, models
from odoo.exceptions import ValidationError


class BillCounter(models.Model):
    _name = "bill.counter"
    _description = "CARE billing counter"
    _rec_name = "bill_counter"
    _order = "bill_counter, id"

    company_id = fields.Many2one(
        "res.company", required=True, default=lambda self: self.env.company, index=True
    )
    bill_counter = fields.Char(string="Counter name", required=True)
    x_care_id = fields.Char(string="CARE location ID", required=True, copy=False)
    x_care_facility_id = fields.Char(string="CARE facility ID", required=True, index=True)
    is_main_cash = fields.Boolean(string="Main cash counter")
    _care_counter_unique = models.Constraint(
        "UNIQUE(company_id, x_care_id)", "This location already has a counter in this company."
    )

    def write(self, vals):
        if {"company_id", "x_care_id", "x_care_facility_id"} & vals.keys():
            for counter in self:
                changed = (
                    vals.get("company_id", counter.company_id.id) != counter.company_id.id
                    or vals.get("x_care_id", counter.x_care_id) != counter.x_care_id
                    or (
                        counter.x_care_facility_id
                        and vals.get("x_care_facility_id", counter.x_care_facility_id)
                        != counter.x_care_facility_id
                    )
                )
                if (
                    changed
                    and "cash.session" in self.env
                    and self.env["cash.session"].search_count([("counter_id", "=", counter.id)], limit=1)
                ):
                    raise ValidationError(self.env._("A counter with cash sessions cannot be remapped."))
        return super().write(vals)
