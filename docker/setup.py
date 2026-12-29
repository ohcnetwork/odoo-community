"""Run in the Odoo shell: the admin, the user Care signs in with, and journals for payments from Care."""
import os

# Community leaves out some accounting menus unless this group is given
ACCOUNTANT = ["account.group_account_user", "account.group_account_manager"]
HR = ["hr.group_hr_manager", "payroll.group_payroll_manager", "hr_attendance.group_hr_attendance_manager", "hr_holidays.group_hr_holidays_manager"]
CLAIMS = ["care_insurance.group_insurance_manager"]


def groups(names):
    found = [env.ref(name, raise_if_not_found=False) for name in names]  # noqa: F821
    return [(4, group.id) for group in found if group]


env = env(context={**env.context, "no_reset_password": True})  # noqa: F821
admin = env.ref("base.user_admin")
admin.write({"password": os.environ["ODOO_ADMIN_PASSWORD"], "group_ids": groups([*ACCOUNTANT, *HR, *CLAIMS])})

if "tour_enabled" in admin._fields:
    admin.tour_enabled = False  # Odoo's pointer for beginners covers the first button of each screen
# Only people Care or the admin adds get an account. Odoo's default lets anybody create one on the sign-in page
env["ir.config_parameter"].set_str("auth_signup.invitation_scope", "b2b")
if env.company.email_secondary_color in (False, "#875A7B", "#714B67"):
    env.company.email_secondary_color = "#065f46"  # Buttons in emails and on the portal: Care's green, not Odoo's purple
if os.environ.get("ODOO_COMPANY"):
    env.company.name = os.environ["ODOO_COMPANY"]

login = os.environ["CARE_ODOO_USERNAME"]
care = env["res.users"].search([("login", "=", login)]) or env["res.users"].create({"name": "Care", "login": login})
# Care creates users and partners, posts invoices and keeps staff records
care.write({"password": os.environ["CARE_ODOO_PASSWORD"], "group_ids": groups(["base.group_system", *ACCOUNTANT, *HR, *CLAIMS])})


def journal(code, name, journal_type):
    """The journal Care's payments of this kind go to. One somebody already chose is kept."""
    Journal = env["account.journal"]
    found = Journal.search([("x_care_journal_code", "=", code)], limit=1)
    if not found:
        found = Journal.search([("type", "=", journal_type), ("x_care_journal_code", "=", False)], limit=1)
        if code == "credit" or not found:
            found = Journal.create({"name": name, "type": journal_type, "code": name[:4].upper()})
        found.x_care_journal_code = code
    return found


if os.environ.get("ODOO_URL"):
    # The address in emails. Without the freeze, the admin's next sign-in replaces it with the address they used
    env["ir.config_parameter"].set_str("web.base.url", os.environ["ODOO_URL"])
    env["ir.config_parameter"].set_bool("web.base.url.freeze", True)
    # PDFs load their styles from Odoo itself, so they don't depend on DNS or the proxy
    env["ir.config_parameter"].set_str("report.url", "http://localhost:8069")

journal("cash", "Cash", "cash")
journal("credit", "Care of Account", "bank")
bank = journal("bank", "Bank", "bank")
# Cards and UPI go through the bank journal, as methods of their own
Method = env["account.payment.method.line"]
for code, name in [("card", "Credit Card"), ("debit", "Debit Card"), ("upi", "UPI")]:
    for direction in ("inbound", "outbound"):
        if not Method.search_count([("x_care_payment_code", "=", code), ("payment_type", "=", direction)]):
            manual = env.ref(f"account.account_payment_method_manual_{direction.removesuffix("bound")}")
            Method.create({"name": name, "journal_id": bank.id, "payment_method_id": manual.id, "x_care_payment_code": code})
env.cr.commit()
print(f"Ready: {env['ir.module.module'].search_count([('state', '=', 'installed')])} modules installed")
