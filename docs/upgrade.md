# Upgrade and cutover

## Keep the CARE theme

Keep `care_theme` in the add-ons path. On a copy of an existing database, upgrade the installed module with `odoo -d DATABASE -u care_theme --stop-after-init` while other Odoo processes are stopped. On a new database use `-i care_theme`. The standard Compose bootstrap includes the theme. Refresh browser assets and verify the login, enabled authentication methods, app launcher, company switcher and direct links with a regular user.

The theme is independent of billing, inventory and staff synchronization. To use Odoo's standard appearance, set `ODOO_THEME=false` and uninstall the theme through Odoo. Changing the flag alone leaves an installed theme in place.

## Upgrade from 0.5.1 to 0.6.0

1. Rehearse on copies of both systems. Pause new writes. Finish or cancel existing preparations using the old version. It could already have posted them as issued stock. Resolve transfers, drain the movement queue, reconcile shelf counts, stop workers and Beat, and take coordinated backups of both databases and the Odoo filestore. The migration cannot infer a reservation from an older issue.
2. Before upgrading, run the duplicate-charge check below. Replace the Odoo add-ons and, with the server stopped, run `odoo -d DATABASE -u care_connector,care_inventory --stop-after-init`. Verify **CARE Connector 20.0.2.4.0** and **CARE Pharmacy Inventory 20.0.2.3.0**. Restart Odoo. Keep CARE writes paused during the upgrade. Older clients can no longer post new patient issues without a reservation.
3. Install the **0.6.0** wheel on every CARE process. Run `python manage.py migrate` and confirm `0009_dispense_reservations`. Review [prescription and custody settings](../care_plugin/README.md) with the pharmacy lead. Plan for two staff logins per transfer. Review any prior partial fills against the original prescription before supplying further medication.
4. Run `python manage.py sync_odoo_inventory` and `python manage.py check_odoo_sync --json`. Confirm the company, the dispense reservation capability, the open holds and the free quantity per lot. Restart workers and one Beat scheduler. Use the standard CARE frontend. If a staging system used an experimental inventory UI patch, redeploy its regular frontend before reopening access.
5. Run the [acceptance checks](inventory-care.md#acceptance-check) with test stock. Confirm a second counter cannot use held stock even before the worker runs. Reopen staff access only after reconciling. For rollback, freeze writes, account for all intervening reservations and financial records and restore both systems together.

The new Odoo index allows a CARE charge on one posted invoice per company. On the Odoo rehearsal database, check for historic duplicate lines. If rows are returned, reconcile the originals, reversals and reissues with accounting before upgrading. Preserve the ledger and the CARE references.

```sql
SELECT company_id, x_care_id, COUNT(*)
FROM account_move_line
WHERE parent_state = 'posted' AND x_care_id IS NOT NULL
GROUP BY company_id, x_care_id
HAVING COUNT(*) > 1;
```

Before reopening billing, [verify amounts and rounding](community.md#check-an-invoice-from-the-pharmacy). New invoices carry pre-rounding line totals. Events frozen on an earlier server retain their original payloads and final-total check.

## Upgrade from 0.5.0 to 0.5.1

1. Rehearse on copies of both databases. Pause writes and scheduled jobs, drain queued movements and record open reservations. Take coordinated backups of CARE, Odoo and the filestore. For older releases, also apply the cutover precautions below, especially for transfers created before 0.5.0.
2. Upgrade **CARE Pharmacy Inventory 20.0.2.2.0** first. Keep **CARE Connector 20.0.2.3.0**. With Odoo stopped, run `odoo -d DATABASE -u care_inventory --stop-after-init` and restart it. The upgrade fills missing return operations for linked receipt types. Configured routes are preserved. Confirm a test return goes from the dispensing shelf to the vendor.
3. Install the **0.5.1** wheel on every CARE process and run `python manage.py migrate`. Verify `0008_stock_removal_date`. Run `python manage.py sync_odoo_inventory` and `python manage.py check_odoo_sync --json`. Check removal dates, expiry, quantities and open holds before restarting workers, Beat and staff access.
4. Review earlier supplier returns with identical source and destination locations against the vendor record and physical stock. Review past dispenses linked to orders for a different patient, facility or counter with the pharmacy lead. The upgrade does not rewrite completed transfers, patient records or accounting history. Use the hospital's documented correction process.

See the [hospital shift checks](hospital-shift-0.5.1.md) for the failure cases and recovery drills. For rollback, stop writes, reconcile intervening activity and restore both databases, filestore and software together.

## Upgrade from 0.4.0 to 0.5.0

1. Pause new dispatches. Use the old version to **finish or cancel all in-progress linked transfers** and drain all stock events. An earlier dispatch has no corresponding Odoo reservation. The new version rejects receipt without one. Pause other writes, stop CARE workers and Beat, check both stock ledgers and take coordinated backups.
2. Upgrade Odoo first. Install **CARE Connector 20.0.2.3.0** and **CARE Pharmacy Inventory 20.0.2.1.0** together. With Odoo stopped, run `odoo -d DATABASE -u care_connector,care_inventory --stop-after-init`. Restart the Odoo server. Allow the CARE service account to use the new POST routes `/api/care/inventory/reserve` and `/api/care/inventory/release` if a proxy restricts routes.
3. Install the **0.5.0** wheel on every CARE process. Run `python manage.py migrate` and verify `0007_transfer_reservations`. The migration retains completed movement history and adds the reservation state and native Odoo move ID. Keep the existing inventory sync settings. Do not mix versions of the API and workers.
4. Run `python manage.py sync_odoo_inventory` and `python manage.py check_odoo_sync --json`. Start workers and Beat. Rehearse the [transfer acceptance check](inventory-care.md#acceptance-check), including a cancellation before receipt. Check that disconnecting Odoo prevents a new dispatch. Resume operations when the balances match.

Before rollback, stop writes and reconcile every assigned move and pending release. Restore both databases, the filestore and matching software together. Keep test restores isolated from the production company.

## Upgrade the standard plugin from 0.3.0 to 0.4.0

This upgrade connects eligible stores and publishes Product Knowledge automatically whenever inventory sync is enabled, including through paired mode. Rehearse on a restored copy. If you are upgrading from 0.2.0, review the earlier billing and catalog steps below as well. For the original hospital deployment, follow the [reference cutover](#cutover-from-the-reference-installation).

1. **Pause and reconcile.** Stop new writes and scheduled work, finish open transfers and patient returns, drain queued movements and stop the old workers. Record balances, reservations, orders in transit and lot expiry by shelf. Back up CARE, Odoo and the Odoo filestore together. Retain the old application versions.
2. **Review every CARE facility.** Identify active stores and check which ones [qualify for automatic connection](inventory-care.md#before-connecting). A store with native nonzero balances or open orders is skipped until these are resolved. Once any store connects, new batches for that facility come from Odoo. Check active Product Knowledge records for the correct facility scope, type, unit system and code.
3. **Upgrade Odoo first.** Deploy the matching add-ons, including `care_inventory` **20.0.2.0.0**. With other Odoo processes stopped, run `odoo -d DATABASE -u care_connector,care_inventory --stop-after-init` against the intended database. Restart Odoo and verify service account access, lot tracking, expiry, storage locations and units of measure. Select **Settings → CARE → Receiving warehouse** if the company has multiple warehouses.
4. **Upgrade CARE.** Install the **0.4.0** wheel on the API, worker and scheduler. Run `python manage.py migrate` and verify the plugin migrations through `0006`. Migration `0004` creates the Product Knowledge queue and store links. Migration `0005` adds transfer destinations, order IDs and reversals. Migration `0006` enforces the distinction between transfers and patient movements. Keep all workers stopped until the code and schema match.
5. **Run the first inventory cycle with writes paused.** With inventory sync enabled, run `python manage.py sync_odoo_inventory`. Compare the connected and skipped stores, stock variants and balances with the inventory review. Existing store UUIDs reuse their Odoo shelves. Existing [explicit batch mappings](inventory-care.md#existing-explicit-mappings) keep their identifiers and history. No name-based merge converts historical variants. Avoid receiving an already linked lot under a second variant.
6. **Verify and reopen.** Confirm `python manage.py check_odoo_sync --json` reports the expected company and current stock. Inspect all four queues. Start the upgraded workers and one Beat scheduler. Repeat the [acceptance check](inventory-care.md#acceptance-check) in rehearsal, including the dispatch hold, confirmed receipt and reversal. Reopen writes only after the counts agree.

If rollback is needed, pause both systems. Record any new receipts, holds and pending events since the backup. Reconcile these before restoring the paired databases, filestore and matching code. Disabling sync alone cannot replay movements into CARE's native stock history.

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
5. **Prepare stock cutover.** Close native requests, receipts and transfers. Reconcile physical counts and choose a clean dispensing store or reconcile native CARE stock to zero. Check units and facility scope on Product Knowledge. Resolve historical returns outside the new movement ledger.
6. **Enable progressively.** Install the Odoo modules first, then the CARE wheel and migrations. Run the [initial inventory sync](inventory-care.md#start-synchronization) to create receiving destinations and stock variants. Seed opening stock once in Odoo using standard operations. Verify each lot, expiry, reservation and balance in both systems. Enable the worker and a single scheduler. Compare stock and financial reports for the first operating cycle. Keep all exception queues visible to operators.
7. **Roll back as a pair.** Pause writes and synchronization. Preserve the new audit trails. Reconcile movements and payments since the backup before restoring coordinated data and code. Never run the old and new integration workers at the same time.

An Odoo company with the older India payroll modules must separately review rates, schedules, rounding and tax rules before another payroll cycle. Their defaults are not part of the CARE India localization.
