from decimal import Decimal, InvalidOperation

from odoo import api, fields, models
from odoo.exceptions import ValidationError


class ResCompany(models.Model):
    _inherit = "res.company"

    counter_cash_journal_id = fields.Many2one(
        "account.journal",
        string="Counter Cash Journal",
        domain=[("type", "=", "cash")],
        check_company=True,
    )
    main_cash_journal_id = fields.Many2one(
        "account.journal",
        string="Main Cash Journal",
        domain=[("type", "=", "cash")],
        check_company=True,
    )
    care_denomination_values = fields.Char(
        string="Cash denominations",
        help="Comma-separated note and coin values in the company currency. Leave empty for amount-only handovers.",
    )
    care_cash_denominations = fields.Json(compute="_compute_care_cash_denominations")

    @api.depends("care_denomination_values", "currency_id.rounding")
    def _compute_care_cash_denominations(self):
        for company in self:
            company.care_cash_denominations = company._care_parse_denominations()

    @api.constrains("care_denomination_values", "currency_id")
    def _check_care_cash_denominations(self):
        for company in self:
            company._care_parse_denominations()

    def _care_parse_denominations(self):
        if not self.care_denomination_values:
            return []
        try:
            parts = self.care_denomination_values.split(",")
            values = {Decimal(value.strip()) for value in parts}
            step = Decimal(str(self.currency_id.rounding))
            if len(values) == len(parts) and all(
                value.is_finite() and value > 0 and value % step == 0 for value in values
            ):
                return [float(value) for value in sorted(values, reverse=True)]
        except InvalidOperation:
            pass
        raise ValidationError(
            self.env._("Enter distinct positive cash values in the company's currency precision.")
        )

    @api.constrains("counter_cash_journal_id", "main_cash_journal_id", "currency_id")
    def _check_care_cash_journals(self):
        for company in self:
            counter = company.counter_cash_journal_id
            main = company.main_cash_journal_id
            if counter and main and counter.default_account_id == main.default_account_id:
                raise ValidationError(self.env._("Choose separate accounts for counter cash and main cash."))
            for journal in counter | main:
                if (
                    journal.type != "cash"
                    or journal.company_id != company
                    or (journal.currency_id and journal.currency_id != company.currency_id)
                ):
                    raise ValidationError(self.env._("Choose cash journals in this company's currency."))
