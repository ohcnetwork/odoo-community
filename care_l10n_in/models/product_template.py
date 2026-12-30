import re
from decimal import Decimal

from odoo import api, models
from odoo.exceptions import ValidationError


class ProductTemplate(models.Model):
    _inherit = "product.template"

    @api.model
    def _care_local_values(self, data):
        values = super()._care_local_values(data)
        company = self.env.company
        if company.account_fiscal_country_id.code == "IN" and data.hsn:
            code = data.hsn.strip()
            if not re.fullmatch(r"[0-9]{4}(?:[0-9]{2}){0,2}", code) or len(code) < int(
                company.l10n_in_hsn_code_digit or 0
            ):
                raise ValidationError(self.env._("Invalid HSN/SAC code for this company."))
            values["l10n_in_hsn_code"] = code
        return values

    @api.model
    def _care_sale_taxes(self, taxes):
        company = self.env.company
        if company.account_fiscal_country_id.code != "IN" or not taxes:
            return super()._care_sale_taxes(taxes)

        rates = {}
        for tax in taxes:
            code = (tax.tax_code or tax.tax_name).strip().lower()
            rate = Decimal(str(tax.tax_percentage))
            if code in rates or not rate.is_finite() or rate < 0:
                raise ValidationError(self.env._("Invalid or duplicate CARE tax component."))
            rates[code] = rate

        if not rates.keys() & {"gst", "igst", "cgst", "sgst"}:
            return super()._care_sale_taxes(taxes)
        if rates.keys() == {"cgst", "sgst"} and rates["cgst"] == rates["sgst"]:
            kind = "gst"
        elif rates.keys() in ({"gst"}, {"igst"}):
            kind = next(iter(rates))
        else:
            raise ValidationError(self.env._("Use GST, IGST or an equal CGST and SGST pair."))

        total = sum(rates.values())
        if not total:
            company._check_care_zero_gst_tax()
            if not company.care_zero_gst_tax_id:
                raise ValidationError(self.env._("Configure the company's CARE zero GST sales tax first."))
            return company.care_zero_gst_tax_id

        # A domestic and an export IGST can have identical rates and tags.
        # Resolve the domestic chart record, then check the actual tax configuration.
        prefix = "igst" if kind == "igst" else "sgst"
        suffix = format(total.normalize(), "f").replace(".", "_")
        tax = self.env["account.chart.template"].ref(f"{prefix}_sale_{suffix}", raise_if_not_found=False)
        if (
            not tax
            or not tax.active
            or tax.company_id != company
            or tax.country_id != company.account_fiscal_country_id
            or tax.type_tax_use != "sale"
            or tax.l10n_in_reverse_charge
            or tax.l10n_in_is_lut
            or not _matches_gst(tax, kind, total)
        ):
            raise ValidationError(self.env._("Check the active domestic sales tax for this CARE GST rate."))
        return tax


def _matches_gst(tax, kind, total):
    if kind == "igst":
        return (
            tax.amount_type == "percent"
            and tax.l10n_in_gst_tax_type == "igst"
            and Decimal(str(tax.amount)) == total
        )
    children = tax.children_tax_ids
    return (
        tax.amount_type == "group"
        and len(children) == 2
        and set(children.mapped("l10n_in_gst_tax_type")) == {"cgst", "sgst"}
        and all(
            child.amount_type == "percent" and Decimal(str(child.amount)) == total / 2 for child in children
        )
    )
