# Upgrade and cutover

## Keep the CARE theme

Keep `care_theme` in the add-ons path. On a copy of an existing database, upgrade the installed module with `odoo -d DATABASE -u care_theme --stop-after-init` while other Odoo processes are stopped. On a new database use `-i care_theme`. The standard Compose bootstrap includes the theme. Refresh browser assets and verify the login, enabled authentication methods, app launcher, company switcher and direct links with a regular user.

The theme is independent of billing, inventory and staff synchronization. To use Odoo's standard appearance, set `ODOO_THEME=false` and uninstall the theme through Odoo. Changing the flag alone leaves an installed theme in place.

## Upgrade the standard plugin from 0.2.0 to 0.3.0

1. Take coordinated backups and pause writes, workers and Beat. Check old billing and stock queues. Pay particular attention to partial, queued or failed CARE payment outcomes. Reconcile any earlier exports of those payments with accounting. The new queue accepts only complete payments.
2. Upgrade **care_connector** and **care_inventory** in Odoo first. Set **Settings → CARE → CARE web address** per company. Verify the service account permissions, journals, currency and [invoice rounding](community.md#rounding). The new endpoints accept existing document fingerprints. Older workers can finish queued requests without link fields.
3. Install the 0.3.0 CARE wheel on the API, worker and scheduler. Apply migrations through `0003_catalogentry`. Existing individual flags remain valid. Set `CARE_ODOO_CATALOG_SYNC=true` to include services and categories in `sync_to_odoo all`, or enable paired mode to include catalog, billing and stock. Check explicit feature overrides on all processes.
4. Reconcile the service catalog and use [link repair](community.md#existing-invoices-and-payments) for earlier acknowledged documents in each facility. Verify older, posted and cancelled records. Financial history import is separate and optional. Run `python manage.py check_odoo_sync` and the paired acceptance checks before reopening writes. Verify that the queues drain.
5. If a rollback is required, stop all writers, preserve unsent events and reconcile changes since the backup. Restore both applications, their databases and the Odoo filestore together. Keep the old worker offline until the matching versions are restored.

## Cutover from the reference installation

This release changes data ownership, authentication and financial identity. A clean installation is the recommended starting point. No automatic legacy database conversion is included.

1. **Freeze writes.** Disable scheduled jobs, stop the old CARE plugin and drain its workers. Record open sessions, outstanding transfers, invoices, payments, vendor bills, supplier payouts, goods in transit and stock by location and lot. Export previous cash review classifications with the session history. Resolve open items with the responsible teams.
2. **Back up and rehearse.** Back up CARE, PostgreSQL and the Odoo filestore together, retain the old code and verify a restore off production. Export any claim data and supporting documents required for retention. Keep an immutable copy before uninstalling any module.
3. **Retire legacy workflows with their original code available.** Review and uninstall `care_insurance`, `care_vendor_payments` and `grn_number_in_vendor_bill` on the rehearsal database. Removing modules can remove their fields and records. Disable external payout credentials and callback registrations separately. Verify access to the standard Odoo login and MFA. Review existing provisioned accounts, privileged roles and links. Rotate the old service secret and create a new dedicated account.
4. **Reconcile identities.** Resolve duplicate CARE IDs within each company on contacts, categories, product templates, invoices, payments and counters. Check user IDs across the database and charge IDs within each invoice. Assign each existing counter its owning company and CARE facility and location UUIDs. Review shared records and determine the owning company explicitly. Separate mixed stock and billing products. Preserve historical documents. Old documents without a matching payload fingerprint require manual reconciliation. Do not resubmit their IDs or fabricate hashes. Remove previous CARE delivery, credit-source and claim settings. Keep old extension data in the backup.
5. **Cut stock over once.** Close pending native receipts and reconcile physical counts. Choose a clean dispensing store or reconcile native CARE stock to zero. Seed actual opening stock in Odoo using standard operations. Map exact units and lots. Confirm stock, reservations, expiry and returns before reopening the pharmacy. Resolve returns of historical dispenses outside the new movement ledger.
6. **Enable progressively.** Install the new modules and plugin, run migrations and perform the documented checks. Enable the worker and a single scheduler. Compare stock and financial reports for the first operating cycle. Keep all exception queues visible to operators.
7. **Roll back as a pair.** Pause writes and synchronization. Preserve the new audit trails. Reconcile movements and payments since the backup before restoring coordinated data and code. Never run the old and new integration workers at the same time.

An Odoo company with the older India payroll modules must separately review rates, schedules, rounding and tax rules before another payroll cycle. Their defaults are not part of the CARE India localization.
