"""Configure a dedicated service account in a local Odoo shell."""

import os

from odoo import Command

env = env(context={**env.context, "no_reset_password": True})  # noqa: F821
company = env.company
country = os.getenv("ODOO_COUNTRY")
if country and company.country_id.code != country:
    raise ValueError(
        "Changing an existing company's country requires manual localization"
    )
if name := os.getenv("ODOO_COMPANY"):
    company.name = name
if care_url := os.getenv("CARE_BASE_URL"):
    company.care_base_url = care_url
if url := os.getenv("ODOO_URL"):
    env["ir.config_parameter"].set_str("web.base.url", url)
    env["ir.config_parameter"].set_bool("web.base.url.freeze", True)
    # PDFs load their styles from Odoo itself, so they don't depend on DNS or the proxy
    env["ir.config_parameter"].set_str("report.url", "http://localhost:8069")

# Enable only the native Inventory features used by CARE. Resolve the same
# implied groups as Settings (including both groups for lot tracking) without
# saving unrelated settings. care_inventory already requires product_expiry.
features = ["group_uom", "group_stock_production_lot", "group_stock_multi_locations"]
settings = env["res.config.settings"]
enable_locations = not settings.default_get(features)["group_stock_multi_locations"]
for _, targets, feature in settings._get_classified_fields(features)["group"]:
    targets._apply_group(feature)

if enable_locations:
    # Mirror Odoo's first-time storage location setup for internal transfers.
    env["stock.warehouse"].search([]).int_type_id.active = True
    for xmlid in (
        "stock.stock_location_view_tree2_editable",
        "stock.stock_location_view_form_editable",
    ):
        if view := env.ref(xmlid, raise_if_not_found=False):
            view.active = False

billing = os.getenv("ODOO_BILLING", "false").lower() in {"true", "1"}
groups = [
    "base.group_user",
    "stock.group_stock_user",
    "care_connector.group_care_integration",
]
if billing:
    groups += [
        "account.group_account_invoice",
        "product.group_product_manager",
        "base.group_partner_manager",
    ]
if os.getenv("ODOO_HR") == "true":
    groups += ["hr.group_hr_user"]

login = os.environ["CARE_ODOO_USERNAME"]
users = env["res.users"].with_context(active_test=False)
service = users.search([("login", "=", login)])
if service and (
    service.company_id != company
    or not service.active
    or service.has_group("base.group_system")
    or not service.has_group("care_connector.group_care_integration")
):
    raise ValueError("Choose a dedicated CARE login that is not already in use")
if not service:
    service = users.create(
        {
            "login": login,
            "name": "CARE Integration",
            "password": os.environ["CARE_ODOO_PASSWORD"],
            "company_id": company.id,
            "company_ids": [Command.set(company.ids)],
            "group_ids": [Command.set([env.ref(group).id for group in groups])],
        }
    )
else:
    service.write({"group_ids": [Command.set([env.ref(group).id for group in groups])]})


def journal(code):
    journals = env["account.journal"]
    domain = [("company_id", "=", company.id), ("type", "=", code)]
    existing = journals.search([*domain, ("x_care_journal_code", "=", code)])
    if existing:
        return existing
    candidates = journals.search(domain)
    if len(candidates) > 1:
        raise ValueError("Select the CARE journal in Odoo before enabling billing")
    selected = candidates or journals.create(
        {"name": code.title(), "type": code, "code": code.upper()}
    )
    selected.x_care_journal_code = code
    return selected


if billing:
    # Opt-in for local trials with CARE's default final invoice precision.
    if os.getenv("ODOO_WHOLE_UNIT_ROUNDING") == "true" and not company.care_rounding_id:
        gain = company.default_cash_difference_income_account_id
        loss = company.default_cash_difference_expense_account_id
        if not gain or not loss:
            raise ValueError("Configure rounding accounts under Settings → CARE")
        company.care_rounding_id = env["account.cash.rounding"].create(
            {
                "name": "CARE whole units",
                "company_id": company.id,
                "rounding": 1.0,
                "rounding_method": "HALF-UP",
                "strategy": "add_invoice_line",
                "profit_account_id": gain.id,
                "loss_account_id": loss.id,
            }
        )
    journal("cash")
    bank = journal("bank")
    methods = env["account.payment.method.line"]
    for code, name in [("card", "Credit Card"), ("debit", "Debit Card")]:
        for direction, suffix in (("inbound", "in"), ("outbound", "out")):
            if not methods.search_count(
                [
                    ("company_id", "=", company.id),
                    ("x_care_payment_code", "=", code),
                    ("payment_type", "=", direction),
                ]
            ):
                methods.create(
                    {
                        "name": name,
                        "journal_id": bank.id,
                        "payment_method_id": env.ref(
                            f"account.account_payment_method_manual_{suffix}"
                        ).id,
                        "x_care_payment_code": code,
                    }
                )
    if country == "IN":
        company._care_configure_upi(bank)
        # What a 0% GST line from CARE means is the accountant's choice. Keep one made in Settings
        kind = os.getenv("ODOO_ZERO_GST")
        if kind and not company.care_zero_gst_tax_id:
            tax = env["account.tax"].with_context(active_test=False).search(
                [
                    ("company_id", "=", company.id),
                    ("type_tax_use", "=", "sale"),
                    ("amount_type", "=", "percent"),
                    ("amount", "=", 0),
                    ("l10n_in_tax_type", "=", kind),
                ],
                limit=1,
            )
            if not tax:
                raise ValueError("Use exempt, nil_rated or non_gst for ODOO_ZERO_GST")
            tax.active = True
            company.care_zero_gst_tax_id = tax
env.cr.commit()
