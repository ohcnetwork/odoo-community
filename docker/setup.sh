#!/bin/bash
# Local bootstrap. The web service never receives the administrator or CARE credentials.
set -euo pipefail
[[ "$ODOO_DB" =~ ^[a-zA-Z0-9_]+$ ]] || { echo "Invalid database name" >&2; exit 1; }
[[ -z "${ODOO_COUNTRY:-}" || "$ODOO_COUNTRY" =~ ^[A-Z]{2}$ ]] || { echo "Use an ISO country code" >&2; exit 1; }

# Accept the same spellings as the CARE plugin, including paired mode.
ODOO_THEME=${ODOO_THEME:-true}
for feature in ODOO_BILLING ODOO_HR ODOO_CASH_SESSIONS ODOO_WHOLE_UNIT_ROUNDING ODOO_THEME; do
    value=${!feature:-false}
    case "${value,,}" in
        true|1) export "$feature=true" ;;
        false|0) export "$feature=false" ;;
        *) echo "Use true or false for $feature" >&2; exit 1 ;;
    esac
done

modules=care_inventory
if [[ "${ODOO_COUNTRY:-}" == IN ]]; then modules+=,care_l10n_in; fi
if [[ "${ODOO_BILLING:-false}" == true ]]; then modules+=,account_discounts; fi
if [[ "${ODOO_CASH_SESSIONS:-false}" == true ]]; then
    [[ "${ODOO_BILLING:-false}" == true ]] || { echo "Cash sessions require billing" >&2; exit 1; }
    modules+=,cash_denomination
fi
if [[ "${ODOO_HR:-false}" == true ]]; then modules+=,care_hr_roster; fi
# -u refreshes an installed theme even if automatic installation is disabled.
# The same goes for optional HR add-ons installed from Apps. Odoo skips the ones that aren't installed.
updates=care_connector,$modules,care_theme,care_hr,care_hr_roster,care_hr_lifecycle,care_hr_development,payroll,payroll_account,care_payroll
if [[ "$ODOO_THEME" == true ]]; then modules+=,care_theme; fi

run() { /entrypoint.sh odoo "$@"; }
exists=$(PGPASSWORD=$PASSWORD psql -h "$HOST" -U "$USER" -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname = '$ODOO_DB'")
if [[ -z "$exists" ]]; then
    run -d "$ODOO_DB" -i base --stop-after-init
    run shell -d "$ODOO_DB" --no-http <<'PY'
import os
code = os.getenv("ODOO_COUNTRY")
if code:
    country = env["res.country"].search([("code", "=", code)])
    if not country:
        raise ValueError("Unknown country")
    env.company.country_id = country
env.ref("base.user_admin").password = os.environ["ODOO_ADMIN_PASSWORD"]
env.cr.commit()
PY
else
    # An old reference deployment needs reconciliation and uninstalls before upgrading.
    legacy=$(PGPASSWORD=$PASSWORD psql -h "$HOST" -U "$USER" -d "$ODOO_DB" -tAc \
        "SELECT name FROM ir_module_module WHERE state = 'installed' AND name IN ('care_insurance','care_vendor_payments','grn_number_in_vendor_bill')")
    [[ -z "$legacy" ]] || { echo "Legacy modules installed. Follow docs/upgrade.md first." >&2; exit 1; }
fi
run -d "$ODOO_DB" -i "$modules" -u "$updates" --stop-after-init
run shell -d "$ODOO_DB" --no-http < /mnt/care-addons/docker/setup.py
