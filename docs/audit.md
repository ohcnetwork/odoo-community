# CARE and Odoo Community integration audit

**Scope.** The review started from `ohcnetwork/odoo-community` at `154edac`. It covered the Odoo API, CARE plugin, authentication, identity mapping, purchasing and dispensing, billing and cash, localization, deployment scripts and release contents. The CARE reference was `ohcnetwork/care` at `a9010b62dd5b54e17fcf37dba0289be73333a3c8`. The changes live in the extension and require no changes to CARE core. The target is Odoo Community 20, PostgreSQL and Python 3.13. The first migration depends on CARE EMR migration `0090_detectedissue_note`.

## Findings and changes

| Risk | Original behavior | Change and verification point |
| --- | --- | --- |
| High | CARE identity handling in the user sync, staff actions and login theme could grant Odoo access or change an existing login. The bootstrap granted administrative permissions. | Removed the login theme, password reset and automatic account provisioning paths. Odoo manages sign-in, passkeys and invitations. Staff and cash attribution require existing links. Check the service account has a single company and only the groups needed. |
| High | Generic Odoo credentials could be accepted by integration routes. Shared lookups could match a different company. Catching an error after a write could leave partial data. | Centralized non-interactive authentication in `care_connector/authentication`. Require internal service group membership, a writable credential and business permissions. Restrict the company context. Use savepoints, scoped lookups and database constraints. Check access denials, company separation and rollback in the HTTP tests. |
| High | The previous transport could log credentials or patient details. Some handlers returned internal errors. | Remove payload, query and credential logging from the connector. Disable redirects, bound network timeouts and limit error responses. Billing transmits the minimum customer fields used by the workflow. Stock API payloads omit patient IDs and names. Inspect proxy, worker and database logging separately. |
| High | CARE delivery updates created vendor bills from orders, with reference-site receipt sequences, supplier exceptions and a payout workflow. There was no matching Odoo dispensing ledger. | Retire the vendor bill, GRN and payout integrations. Use native Odoo purchase orders, actual receipts, transfers, stock counts and returns. The new `care_inventory` add-on exposes exact unreserved stock and posts a unique movement for each CARE issue or return allocation and reversal. |
| High | Two independent stock histories could double-count supply or lose a dispense. | The CARE extension protects mapped stores from native purchasing and transfers. It locks the inventory row, records movements with the clinical write and rejects stale or failed stock. Reconciliation excludes pending changes, checks revisions and publishes zeros. Verify the [purchase-to-return scenario](inventory-care.md). |
| High | Financial requests could be submitted twice, a missing invoice could become an advance and totals could diverge. | Freeze newly issued documents in a transactional queue. Retry by account and verify document identity, target, amount and Odoo totals. Preserve both systems' references. Check the status of unpaid, paid and cancelled documents before retrying. |
| High | Cash operations and counter selection lacked consistent facility, actor and location checks. | Scope the CARE routes by payment permission and location, Odoo counters by facility and company and operations by session owner. Guard closed balances and outstanding transfers. Reconcile pending payments before closing. |
| High | Insurance tags, insurer payment rules and claims reflected a different workflow. | Removed the insurance add-on, claim paths, configuration and related billing fields. Patient payments are in scope. Third-party settlements and adjustments stay outside this export. Preserve legally required historical records using the [upgrade plan](upgrade.md). |
| Medium | State, tax, bank and cash defaults assumed a particular jurisdiction. | Move GST classification, PAN, HSN/SAC and UPI handling to `care_l10n_in`. Generic billing uses existing configured sales taxes and journals. Cash uses company currency and configured denominations. Verify India setup against representative invoices with a local accountant. |
| Medium | The repository mixed deployment code and multiple HR, payroll, finance and UI projects. | Package five explicit add-ons. Include manifests, descriptions, icons and tests. Keep the CARE Python package and optional cash frontend separate. Staff integration is opt-in. Exclude lifecycle, training, roster and payroll projects from the Odoo Apps bundle. |

## Operating boundaries

- Each enabled deployment targets one Odoo database and primary company. Inventory locations and batches are explicitly mapped. The staff and billing switches are deployment-wide. Keep unrelated legal entities separate.
- A dispensing unit must equal one Odoo inventory unit. Confirm the conversion on purchase packs in Odoo. Use dedicated internal shelves. Fractional remainders, serial-numbered items, sealed packages, child bins and consignment are excluded. A new lot needs a corresponding CARE Product and mapping before dispensing.
- Stock sync is asynchronous. A simultaneous Odoo reservation can still cause an issue to fail after CARE commits. Keep competing withdrawals off dispensing shelves. Monitor pending queue age, failed events and the last successful refresh. Reconcile with the pharmacist before retrying. The integration cannot guarantee a distributed transaction.
- Protect backups, worker access and queued billing data. The billing queue contains identifiable information until acknowledgement. Record identifiers and Odoo accounting data remain after delivery. Define retention and access reviews with the operator.
- Legacy data migration, regulatory certification, independent penetration testing, performance testing at hospital scale and validation of third-party payroll calculations are outside this review. No production database or patient data was used.

## Verification on disposable databases

The tests used native Odoo Community 20.0, PostgreSQL 17 and the CARE revision above. Test data and local credentials were disposable. Counts below cover the integration's own test cases. Odoo also runs framework checks.

| Suite | Result | Coverage |
| --- | --- | --- |
| CARE with migrations | 59 passed | Stock rules, transactional queues, billing, access, staff, configuration and transport. Three live tests run separately |
| Live stock | 1 passed | A validated Odoo purchase receipt supplied 10 units. CARE rejected 11, dispensed 4, replayed the same issue, returned 3, reversed the return and cancelled the issue. Balances were 10, 6, 6, 9, 6 and 10. Four distinct completed Odoo moves remained |
| Live billing | 2 passed | Issued invoice, bank payment, replay of both requests, cancellation of a separate advance and an unpaid invoice |
| Odoo connector | 22 passed | Authentication, API key access, company isolation, rollback, document identity, refunds, payment limits and cancellation rules |
| Odoo pharmacy | 8 passed | Lot and untracked stock, unmapped receipts, reservations, expiry, permissions and reversals |
| Odoo India, cash and discounts | 15 passed | Six localization tests, eight cash tests and one discount test |
| Optional Odoo staff and roster | 25 passed | Staff update and retirement, restricted access, roster management and explicit leave permission |
| Cash frontend | 4 passed | Type checking, lint and production build also passed. npm audit found no known advisories at review time |

The service account bootstrap ran twice on the same local company. The packaging checks compared archive entries with the source files. Django found no ungenerated model migrations. The Compose configuration and shell syntax passed validation. The complete Docker image build, remote CI run, browser walkthrough and Odoo Apps review remain unverified.

## Release checks

1. Run the [installation checks](community.md#checks) with and without the optional India and cash modules. Test the [CARE plug](../care_plugin/README.md#tests) and complete a live stock cycle on a disposable database. Rehearse failed delivery and recovery.
2. Restore a representative staging backup, follow the [cutover checklist](upgrade.md) and reconcile counts, payments and company permissions. Confirm invoice rounding, refunds, unsupported tax configurations, worker restart and cash handover. Measure snapshot duration at expected stock volume.
3. Run `python scripts/package_addons.py`. Review each manifest, its license, external Python dependencies and the generated archive list. Use a clean versioned release branch containing only the modules intended for Odoo Apps. Supply support and privacy information, capture current screenshots with fictional data and verify the Apps listing and installation on the target host.
4. Publish only after the operator has signed off on the workflows, supported versions and recovery procedures. The generated files are release candidates. Packaging does not submit or validate a listing with Odoo.
