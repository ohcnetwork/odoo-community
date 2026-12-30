from odoo import api, fields, models
from odoo.exceptions import ValidationError


class ResCompany(models.Model):
    _inherit = "res.company"

    care_zero_gst_tax_id = fields.Many2one(
        "account.tax",
        string="CARE zero GST sales tax",
        check_company=True,
        domain=[
            ("type_tax_use", "=", "sale"),
            ("amount_type", "=", "percent"),
            ("amount", "=", 0),
            ("l10n_in_tax_type", "in", ["exempt", "nil_rated", "non_gst"]),
        ],
        help="Use only if every unqualified zero GST line in CARE has this classification.",
    )

    @api.constrains("care_zero_gst_tax_id")
    def _check_care_zero_gst_tax(self):
        for company in self:
            tax = company.care_zero_gst_tax_id
            if tax and (
                company.account_fiscal_country_id.code != "IN"
                or tax.company_id != company
                or tax.country_code != "IN"
                or tax.type_tax_use != "sale"
                or tax.amount_type != "percent"
                or tax.amount != 0
                or tax.l10n_in_tax_type not in {"exempt", "nil_rated", "non_gst"}
                or not tax.active
            ):
                raise ValidationError(
                    self.env._(
                        "Choose an active exempt, nil-rated or non-GST sales tax for this Indian company."
                    )
                )

    def _care_configure_upi(self, bank):
        """Optional bootstrap for the demo installer. Preserve manually chosen journals."""
        self.ensure_one()
        if self.account_fiscal_country_id.code != "IN":
            return
        if bank.company_id != self or bank.type != "bank":
            raise ValidationError(self.env._("Choose a bank journal belonging to this company."))
        lines = self.env["account.payment.method.line"]
        for direction, suffix in (("inbound", "in"), ("outbound", "out")):
            if not lines.search_count(
                [
                    ("company_id", "=", self.id),
                    ("x_care_payment_code", "=", "upi"),
                    ("payment_type", "=", direction),
                ]
            ):
                lines.create(
                    {
                        "name": "UPI",
                        "journal_id": bank.id,
                        "payment_method_id": self.env.ref(
                            f"account.account_payment_method_manual_{suffix}"
                        ).id,
                        "x_care_payment_code": "upi",
                    }
                )
