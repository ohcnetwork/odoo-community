from odoo import fields, models


class AccountJournal(models.Model):
    _inherit = "account.journal"

    x_care_journal_code = fields.Selection(
        [("cash", "Cash"), ("bank", "Bank")],
        string="CARE journal code",
        copy=False,
        help="Map one journal per company to each CARE payment method.",
    )
    _care_journal_unique = models.Constraint(
        "UNIQUE(company_id, x_care_journal_code)", "A journal already uses this CARE code in this company."
    )
