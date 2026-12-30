# Installation and configuration

## Choose the deployment

Use Odoo Community 20 on a server where you can install Python add-ons, and CARE with its worker and scheduler. Configure one CARE deployment for one Odoo database and one service user's primary company. That company can have multiple mapped CARE facilities. Use separate configurations for independent legal entities. Never enable deployment-wide HR or billing sync across unrelated facilities.

### Local trial

The Compose configuration binds Odoo to loopback on port 8069. Use fresh test credentials, a new database and fictional data. The admin and integration passwords are applied on account creation. Subsequent password changes belong in Odoo and the CARE secret store.

```sh
export ODOO_ADMIN_PASSWORD="$(openssl rand -hex 24)"
export CARE_ODOO_PASSWORD="$(openssl rand -hex 24)"
export ODOO_DB_PASSWORD="$(openssl rand -hex 24)"
docker compose up -d --build
docker compose logs -f odoo-setup
```

| Compose variable | Default | Effect |
| --- | --- | --- |
| ODOO_COUNTRY | Unset | ISO two-letter country for a new company. Set `IN` before the first start to install India support |
| ODOO_COMPANY, ODOO_URL | Unset | Company name and public URL for generated links |
| ODOO_DB, ODOO_PORT | odoo, 8069 | PostgreSQL database and local HTTP port |
| CARE_ODOO_USERNAME | care-integration | Dedicated internal service login |
| ODOO_BILLING | false | Billing permissions, discount groups and demo journal mappings |
| ODOO_CASH_SESSIONS | false | Cash sessions. Requires billing |
| ODOO_HR | false | Employee and roster modules and HR permission |

Set optional features before startup. Use lowercase `true` to enable one. An existing installation retains its modules when a flag is turned off. The bootstrap updates the dedicated account's assigned groups. It refuses to adopt an unrelated login. A restart does not migrate a legacy installation or change its fiscal country. Keep the database password stable across restarts. Preserve both named volumes and test restoration.

### Managed installation

1. Put the selected Odoo add-on directories on the add-ons path and install `packaging>=23` and `pydantic>=2.7,<3` in the same Python environment as Odoo. Restart Odoo and update the Apps list. Install **CARE Pharmacy Inventory**. Its dependencies include Purchase, Inventory, Expiration Dates and CARE Connector.
2. Select the fiscal localization and company currency. Enable lots and expiry tracking as appropriate. Restrict database selection and network access. Use a trusted reverse proxy with TLS and disable request-body, authorization-header and query-string logging.
3. Create a dedicated internal user with one company, **CARE integration** and Inventory user rights. Use a read/write API key where supported. Grant additional permissions only for the [features you enable](../care_connector/README.rst). Do not use the administrator account.
4. Install the [CARE server plugin](../care_plugin/README.md). Apply its migrations before enabling sync. Run the [inventory acceptance check](inventory-care.md) against an empty dispensing store.
5. Enable and test optional features separately. Monitor both queues and retain the CARE movement history, Odoo journal entries and corresponding backup sets.

## India

Install `care_l10n_in` for an Indian company with `l10n_in`. Confirm the company's GST registration, fiscal position, currency, tax inclusion and rounding with its accountant. The extension uses existing domestic Odoo sales taxes. Send a GST or IGST rate, or an equal CGST and SGST pair. It rejects inconsistent components. If unqualified zero GST always means one classification, configure the company's CARE zero GST sales tax. Mixed exemptions need explicit classification before import.

Keep HSN/SAC and PAN in Odoo unless a trusted import explicitly supplies the typed `hsn` and `pan` fields. The standard CARE plug does not repurpose an arbitrary product identifier or patient demographic field. Assign UPI to one bank method per direction if the CARE deployment supplies the `upi` method. The stock CARE version used for this audit does not expose UPI as a native payment method. No payment gateway, statutory filing, e-invoicing or tax compliance certification is included.

## Optional workflows

- For cash, configure counters in Odoo using both CARE facility and location UUIDs. Link the cashier's existing Odoo account by CARE user UUID. Grant the CARE user payment write and relevant location permissions. Install the [cash frontend](../cash_screens/README.md). Drain pending payments before closing a counter.
- For staffing, install `care_hr` and `care_hr_roster` before enabling CARE staff sync. Odoo administrators control invitations, credentials and group membership. An employee link never grants Odoo sign-in. The nightly task counts patients by department using CARE local time. The optional development, lifecycle and payroll modules have their own data and permissions and are outside the release bundle.
- For billing, configure the [accounting mappings](../care_connector/README.rst), test a round trip and confirm currency and invoice totals. Issue a sample invoice, collect payment, retry it, and verify the Odoo ledger and cash counter. Test a separate refund and cancellation. Keep a daily exception review.

## Checks

```sh
python scripts/package_addons.py
odoo -d care_addon_test -i care_inventory,care_l10n_in,cash_denomination,account_discounts \
  --test-tags /care_connector,/care_inventory,/care_l10n_in,/cash_denomination,/account_discounts --stop-after-init
```

Run this against a disposable Odoo database with these add-ons on its path. Run the paired Django tests from CARE and the live purchase-to-return test in [the stock guide](inventory-care.md). Repeat upgrades on a staging copy with production-like access rules.

### Optional live billing test

This test creates and cancels real accounting documents in a disposable local database. Use fictional records, a generic chart of accounts, and isolated service credentials. Keep `CARE_ODOO_USERNAME` and `CARE_ODOO_PASSWORD` identical in both environments. Leave cash sessions, HR and inventory sync disabled. From the add-ons checkout, with Odoo configured to find these modules, run

```sh
odoo -d carebilling -i care_inventory --stop-after-init
ODOO_BILLING=true odoo shell -d carebilling --no-http < docker/setup.py
odoo -d carebilling --db-filter='^carebilling$' --http-interface=127.0.0.1
```

From the CARE environment run

```sh
export CARE_ODOO_HOST=127.0.0.1 CARE_ODOO_PROTOCOL=http CARE_ODOO_PORT=8069
export CARE_ODOO_DATABASE=carebilling CARE_ODOO_BILLING_E2E=1
python manage.py test care_odoo_community.tests.test_invoice.LiveBillingTests
```

The tests issue an invoice, register a bank payment and replay both requests. A separate case cancels a patient advance and an unpaid invoice and verifies both Odoo references. Fully reconciled payments require an accountant to resolve them in Odoo before a cancellation can succeed. A rejected cancellation remains pending in CARE and blocks later documents for the same account.
