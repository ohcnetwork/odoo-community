# Installation and configuration

## Choose the deployment

Use Odoo Community 20 on a server where you can install Python add-ons, and CARE with its worker and scheduler. Configure one CARE deployment for one Odoo database and one service user's primary company. That company can have multiple mapped CARE facilities. Use separate configurations for independent legal entities. The billing, catalog and HR switches apply to the whole CARE deployment. Keep unrelated legal entities separate.

## Run CARE and Odoo together

1. Install **CARE Theme**, **CARE Connector** and **CARE Pharmacy Inventory**. The theme is independent of synchronization and can also be used on its own. Configure one integration user with inventory, product, billing and partner permissions using the [managed installation steps](#managed-installation). Choose a fiscal localization, configure the journals and test invoice rounding.
2. In Odoo **Settings → CARE → CARE web address**, enter the staff-facing web app root, for example `https://care.example.org`. Leave off API paths, queries, secrets and fragments. The address belongs to the active company. A deployment prefix is supported. Use HTTPS outside localhost. If this company has several warehouses, select the **Receiving warehouse** for new CARE stores.
3. Install the [CARE server plug](../care_plugin/README.md) and run its migrations. Set the same Odoo host, database and service credentials on the API, Celery workers and Beat. In CARE set `CARE_ODOO_PAIRED=true`. This enables service catalog, billing and inventory. You can override any one feature, for example `CARE_ODOO_INVENTORY_SYNC=false` during a phased rollout. Staff and cashier sessions stay off by default.
4. Before accepting new work, review [store eligibility and product units](inventory-care.md#before-connecting) across all facilities, load the existing service catalog and decide which historical bills to import. Keep front-line writes paused during initial reconciliation. Run the commands below in the CARE environment. Rehearse these imports with fictional data in staging first.

```sh
python manage.py sync_to_odoo categories --dry-run
python manage.py sync_to_odoo products --dry-run
# After reviewing the selected records
python manage.py sync_to_odoo categories
python manage.py sync_to_odoo products
python manage.py sync_odoo_inventory
python manage.py check_odoo_sync
```

5. Start the API, workers and one Beat scheduler. The stock worker requests a fresh balance after a transfer or preparation release is acknowledged. Each minute the workers retry billing, service catalog and stock movements, check stores and Product Knowledge, and refresh dispensing balances. Use `python manage.py check_odoo_sync --json` to find failed deliveries, disabled queues with pending work, stale stock, permissions, rounding, journals and missing links. The check exits nonzero on detected problems. Compare the reported company and currency against the intended deployment and verify that pending counts drain.

### Receive stock for dispensing

For inventory alone, set `CARE_ODOO_INVENTORY_SYNC=true` and run `python manage.py sync_odoo_inventory` after applying migrations. The same command runs the full inventory cycle in paired mode. The `sync_to_odoo products` command above publishes billable services. Inventory sync handles **Product Knowledge** independently.

1. Create active Product Knowledge with a defined base unit in CARE. Sync creates one lot-tracked stock variant in Odoo for each active definition. Check the **CARE** tab on the stock product.
2. Check **CARE Pharmacy → Dispensing locations**. Each new eligible CARE store receives a dedicated shelf and receipt operation. Stores with native nonzero balances or open orders are skipped and reconsidered on later runs. Once a facility has a connected store, create new batches for that facility by receiving them in Odoo.
3. In Odoo Purchase, choose that store's **Deliver To** operation. Record the lot and manufacturer’s expiry, then validate receipt. Alternatively, receive centrally and transfer loose units to the shelf. After the next sync, verify the CARE Product and its available quantity. Assign a CARE billing charge separately if required.
4. Follow the [inventory acceptance check](inventory-care.md#acceptance-check) before reopening the pharmacy. Use CARE for patient issues and returns. Saving a dispense requires an immediate Odoo reservation. Handover completes the assigned move. Keep the connection online and [review the prescription controls](inventory-care.md#dispensing-and-patient-returns). A [CARE internal transfer](inventory-care.md#internal-transfers-in-care) between two linked stores in the same facility reserves the exact lot in Odoo at dispatch and completes the same stock move on acceptance.

### Use the CARE workspace

The Compose setup installs `care_theme` by default. On a managed installation, add the module to your Odoo add-ons path, update the Apps list, clear the Apps filter and install **CARE Theme**. Use Odoo's module upgrade action if the original theme is already present. Refresh browser assets after changing the theme.

Open `/odoo` with no startup action to see your apps. The CARE logo returns to the launcher from a record. Use the search button or Ctrl+K to find apps and menus. Odoo permissions determine which entries appear. A direct link still opens its record. A user with an explicit startup action keeps that destination.

The CARE sign-in frame uses Odoo's login form and configured authentication methods. Staff use their Odoo accounts. Access to linked CARE records still requires CARE permissions. The theme does not provision users or establish single sign-on.

### Follow a record from Odoo

| In Odoo | In CARE |
| --- | --- |
| Invoice or credit note → **Open in CARE** | The original invoice in its issuing facility |
| Payment or advance → **Open in CARE** | The matching payment record |
| Invoice or payment → **View billing account** | The billing account shared by related documents |
| Patient contact | Patient profile |
| Service product or category | Charge item definition or service category in facility settings |
| Dispensing history or stock move | Dispense, patient return or internal dispatch order |
| Dispensing location or batch | Location stock or the CARE Product |

Enable the optional CARE links in the invoice and payment list views. Search by CARE invoice number, payment reference or CARE ID. Odoo and CARE retain their own document numbers. Links use identifiers, with no embedded credentials. Each user signs in to CARE with their own permissions. Updating the company's web address updates existing links. An older orderless dispense may have no CARE detail page.

### Existing invoices and payments

Use the facility UUID from CARE. Both commands preview by default. Run with `--apply` only after checking the target company, counts and date window.

```sh
python manage.py sync_odoo_history links --facility "$FACILITY_UUID"
python manage.py sync_odoo_history links --facility "$FACILITY_UUID" --apply
```

The **links** command fills missing navigation fields only for documents with an acknowledged Odoo ID in CARE. Odoo verifies the earlier import, company, CARE ID, patient and existing references. The command never creates, cancels or changes the amount of a financial document. A partial run can be repeated safely. Old hospital-specific imports without a verified acknowledgement need [manual reconciliation](upgrade.md).

```sh
python manage.py sync_odoo_history billing --facility "$FACILITY_UUID" --start 2026-01-01 --end 2026-01-31
python manage.py sync_odoo_history billing --facility "$FACILITY_UUID" --start 2026-01-01 --end 2026-01-31 --apply
python manage.py sync_odoo_billing
```

The **billing** command queues real financial documents for posting. Use a small, reconciled window of CARE creation dates, inclusive in CARE local time. Both dates are required. Issued and balanced invoices come first, followed by active completed patient payments and refunds. Drafts, cancelled documents, third-party payments, adjustments and previously queued records are excluded. Include the target invoice in the window or import it first. Historical cash payments cannot enter a current cashier session. Check fiscal lock dates, taxes and opening balances with accounting. Avoid importing amounts already represented by a ledger cutover or manual entry. History does not reconstruct past cancellation sequences. The queue commits as one transaction before any delivery.

### Currency

Use one currency for the CARE deployment and the Odoo company. CARE sends numeric amounts. The connector posts them in the company currency without conversion. `check_odoo_sync` reports that currency and checks precision. It cannot verify the currency symbol shown in a user's CARE browser or on a printed receipt.

Before enabling billing, compare the currency on a CARE invoice, receipt and printout with the Odoo company and journals. The reference CARE frontend at `b88e9ff9e` formats amounts in INR in `src/components/ui/monetary-display.tsx`. A non-INR deployment needs a frontend and templates that display the intended currency. Changing the Odoo localization alone leaves the CARE display unchanged.

### Check an invoice from the pharmacy

1. Verify the CARE Product has the correct Charge Item Definition. The stock variant follows Product Knowledge. The financial line uses the applied charge, its service definition and its own CARE charge ID. A dispense creates no second sale order or warehouse issue in Odoo when billing runs.
2. Issue the CARE draft. Compare each Odoo invoice line to its applied quantity, unit price, discounts and tax before checking the final rounded amount. Applied surcharges are included in the line's pre-discount unit price. A later catalog edit cannot change a queued invoice. Odoo refuses a second posted use of the same charge in that company. Cancel an unpaid invoice before correcting it.
3. Collect the patient's payment against that invoice. A cash tender of 5 with change of 2 contributes 3. Settle any remainder with a second completed receipt. Confirm the actual journals, the receivable and the links to CARE. An advance remains unallocated. A payment with a missing specified invoice cannot become an advance.
4. For usable returns, confirm the batch first. Check the CARE credit note against the original charge. CARE compares the billed units, account, applied base, surcharges, discounts and tax. It checks aggregate issued and balanced credits for the same sales, including mixed-invoice returns. It stops a credit that would exceed the original invoice total after rounding. Resolve the discrepancy with billing and recheck the recorded stock return before completing the order. Never repeat the physical return to correct its price. Refund only against the correct credit note.
5. Compare total refunds and collections, including cumulative rounding across partial returns. A payment already matched in Odoo cannot be cancelled through the connector. The accountant must review the bank or cash record, undo a match only when justified and retry the original event. Check the new outstanding balance. The queue holds later billing events for that account during an unresolved error.

### Rounding

CARE uses two decimal places for accounting and defaults to **zero decimal places for the final invoice total**. With that configuration select **Settings → CARE → Invoice rounding** and a company cash rounding rule with precision `1.00`, method **Nearest**, strategy **Add a rounding line**, and approved gain and loss accounts. An amount of 8.40 then posts as 8.00 with a separate rounding line. If `INVOICE_FINAL_AMOUNT_PRECISION` already matches the currency precision, ordinary currency rounding normally suffices. Verify the actual settings and representative credit notes and tax-inclusive bills. Configure per-line tax rounding to match CARE. If global tax rounding changes the invoice's tax, the new connector rejects the difference even when the rounded invoice total matches. Amounts on payments must be exactly representable at the accounting and currency precision. Reconcile the payment method and the entered amount before retrying.

## Local trial

For a server on the internet with HTTPS, backups and CARE itself, see [cloud.md](cloud.md).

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
| CARE_BASE_URL | Unset | Staff-facing CARE web app address for this Odoo company |
| CARE_ODOO_PAIRED | false | Enable Odoo billing setup. Also set this variable on CARE separately |
| ODOO_BILLING | Inherits paired mode | Billing permissions, discount groups and demo journal mappings |
| ODOO_WHOLE_UNIT_ROUNDING | false | Create a demo whole-unit rule using the chart’s cash difference accounts if billing is enabled and no rule is selected |
| ODOO_CASH_SESSIONS | false | Cash sessions. Requires billing |
| ODOO_THEME | true | Install CARE Theme. Set to false before first installation for the standard Odoo appearance. Already installed themes are upgraded. |
| ODOO_HR | false | Employee and roster modules and HR permission |

Set optional features before startup. Use lowercase `true` to enable one. An existing installation retains its modules when a flag is turned off. The bootstrap updates the dedicated account's assigned groups. It refuses to adopt an unrelated login. A restart does not migrate a legacy installation or change its fiscal country. Keep the database password stable across restarts. Preserve both named volumes and test restoration.

## Managed installation

1. Put the selected Odoo add-on directories on the add-ons path and install `packaging>=23` and `pydantic>=2.7,<3` in the same Python environment as Odoo. Restart Odoo and update the Apps list. Install **CARE Pharmacy Inventory**. Its dependencies include Purchase, Inventory, Expiration Dates and CARE Connector.
2. Select the fiscal localization and company currency. In Inventory settings enable **Storage Locations**, **Units of Measure & Packagings**, **Lots & Serial Numbers** and **Expiration Dates**. Restrict database selection and network access. Use a trusted reverse proxy with TLS and disable request-body, authorization-header and query-string logging.
3. Create a dedicated internal user with one company, **CARE integration** and Inventory user rights. Use a read/write API key where supported. Grant additional permissions only for the [features you enable](../care_connector/README.rst). Do not use the administrator account.
4. Install the [CARE server plugin](../care_plugin/README.md). Apply its migrations before enabling sync. Run the [inventory acceptance check](inventory-care.md) against an empty dispensing store.
5. Enable and test optional features separately. Monitor the billing, service catalog, Product Knowledge and stock movement queues. Retain the CARE movement history, Odoo journal entries and corresponding backup sets.

## India

Install `care_l10n_in` for an Indian company with `l10n_in`. Confirm the company's GST registration, fiscal position, currency, tax inclusion and rounding with its accountant. The extension uses existing domestic Odoo sales taxes. Send a GST or IGST rate, or an equal CGST and SGST pair. It rejects inconsistent components. If unqualified zero GST always means one classification, configure the company's CARE zero GST sales tax. Mixed exemptions need explicit classification before import.

Keep HSN/SAC and PAN in Odoo unless a trusted import explicitly supplies the typed `hsn` and `pan` fields. The standard CARE plug does not repurpose an arbitrary product identifier or patient demographic field. Assign UPI to one bank method per direction if the CARE deployment supplies the `upi` method. The stock CARE version used for this audit does not expose UPI as a native payment method. No payment gateway, statutory filing, e-invoicing or tax compliance certification is included.

## Optional workflows

- For cash, configure counters in Odoo using both CARE facility and location UUIDs. Link the cashier's existing Odoo account by CARE user UUID. Grant the CARE user payment write and relevant location permissions. Install the [cash frontend](../cash_screens/README.md). Drain pending payments before closing a counter.
- For staffing, install `care_hr` and `care_hr_roster` before enabling CARE staff sync. Odoo administrators control invitations, credentials and group membership. An employee link never grants Odoo sign-in. The nightly task counts patients by department using CARE local time. The optional development, lifecycle and payroll modules have their own data and permissions and are outside the release bundle. The Docker image includes them, so you can install them from Apps, and the bootstrap upgrades the ones already installed.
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
CARE_BASE_URL=https://care.example.org ODOO_BILLING=true odoo shell -d carebilling --no-http < docker/setup.py
odoo -d carebilling --db-filter='^carebilling$' --http-interface=127.0.0.1
```

From the CARE environment run

```sh
export CARE_ODOO_HOST=127.0.0.1 CARE_ODOO_PROTOCOL=http CARE_ODOO_PORT=8069
export CARE_ODOO_DATABASE=carebilling CARE_ODOO_BILLING_E2E=1
python manage.py test care_odoo_community.tests.test_invoice.LiveBillingTests care_odoo_community.tests.test_catalog.LiveCatalogTests
```

The tests check connectivity, issue a two-decimal invoice, register a bank payment, replay both requests and verify the link endpoint. They also create, edit, retire and reactivate a catalog entry using the same Odoo variant. A separate case cancels a patient advance and an unpaid invoice and verifies both Odoo references. Fully reconciled payments require an accountant to resolve them in Odoo before a cancellation can succeed. A rejected cancellation remains pending in CARE and blocks later documents for the same account.
