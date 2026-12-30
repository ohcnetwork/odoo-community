from odoo import api, fields, models
from odoo.exceptions import ValidationError


class CareBillingLink(models.AbstractModel):
    _name = "care.billing.link"
    _description = "CARE billing document link"

    care_payload_hash = fields.Char(copy=False, readonly=True)
    x_care_facility_id = fields.Char(string="CARE facility ID", copy=False, readonly=True)
    x_care_account_id = fields.Char(string="CARE billing account ID", copy=False, readonly=True)
    care_url = fields.Char(string="CARE document", compute="_compute_care_links")
    care_account_url = fields.Char(string="CARE billing account", compute="_compute_care_links")

    @api.depends("company_id.care_base_url", "x_care_id", "x_care_facility_id", "x_care_account_id")
    def _compute_care_links(self):
        for document in self:
            if not (document.company_id and document.x_care_id and document.x_care_facility_id):
                document.care_url = document.care_account_url = False
                continue
            path = ("facility", document.x_care_facility_id, "billing")
            document.care_url = document.company_id._care_url(*path, self._care_route, document.x_care_id)
            document.care_account_url = document.company_id._care_url(
                *path, "account", document.x_care_account_id
            )

    def write(self, vals):
        # Readonly fields in a view are still writable over the ORM.
        identities = {
            "x_care_id",
            "care_payload_hash",
            "x_care_facility_id",
            "x_care_account_id",
        } & vals.keys()
        if self._name == "account.move" and "care_invoice_number" in vals:
            identities.add("care_invoice_number")
        if identities and any(doc[key] and doc[key] != vals[key] for doc in self for key in identities):
            raise ValidationError(self.env._("An existing CARE document cannot be relinked."))
        return super().write(vals)


class AccountMove(models.Model):
    _name = "account.move"
    _inherit = ["account.move", "care.billing.link"]
    _care_route = "invoices"

    x_care_id = fields.Char(string="CARE invoice ID", copy=False, readonly=True)
    care_invoice_number = fields.Char(
        string="CARE invoice number", copy=False, readonly=True, index="trigram"
    )

    _care_invoice_unique = models.Constraint(
        "UNIQUE(company_id, x_care_id)", "This CARE invoice has already been imported."
    )


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    x_care_id = fields.Char(string="CARE charge item ID", copy=False, readonly=True)
    _care_line_unique = models.Constraint(
        "UNIQUE(move_id, x_care_id)", "This charge item already appears on this invoice."
    )
    _care_posted_charge_unique = models.UniqueIndex(
        "(company_id, x_care_id) WHERE parent_state = 'posted' AND x_care_id IS NOT NULL",
        "This CARE charge is already on a posted invoice in this company.",
    )
