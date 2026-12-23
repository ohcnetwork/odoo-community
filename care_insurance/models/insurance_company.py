# -*- coding: utf-8 -*-

from odoo import models, fields, api, _
from odoo.exceptions import UserError


class InsuranceCompany(models.Model):
    _name = "insurance.company"
    _description = "Insurance Company"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _order = "name"

    name = fields.Char(
        string="Insurance Company Name",
        required=True,
        tracking=True,
    )
    code = fields.Char(
        string="Code",
        tracking=True,
    )
    description = fields.Text(string="Description")
    account_id = fields.Many2one(
        "account.account",
        string="Receivable Account",
        help="Account used for insurance receivables when claims are approved",
        tracking=True,
        check_company=True,
    )
    active = fields.Boolean(default=True)
    company_id = fields.Many2one(
        "res.company",
        string="Company",
        default=lambda self: self.env.company,
    )
    claim_count = fields.Integer(
        string="Claims",
        compute="_compute_claim_count",
    )

    @api.depends()
    def _compute_claim_count(self):
        counts = dict(
            self.env["insurance.claim"]._read_group(
                [("insurance_company_id", "in", self.ids)], ["insurance_company_id"], ["__count"]
            )
        )
        for company in self:
            company.claim_count = counts.get(company, 0)

    def action_view_claims(self):
        self.ensure_one()
        return {
            "name": _("Insurance Claims"),
            "type": "ir.actions.act_window",
            "res_model": "insurance.claim",
            "view_mode": "list,form",
            "domain": [("insurance_company_id", "=", self.id)],
            "context": {"default_insurance_company_id": self.id},
        }
