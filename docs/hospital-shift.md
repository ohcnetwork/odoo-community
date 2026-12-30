# Hospital shift rehearsal

CARE 0.6.0 with Odoo Community 20 and PostgreSQL 17. These exercises use disposable databases, fictional patients and test accounting data. Compare with the [0.5.1 rehearsal](hospital-shift-0.5.1.md).

## Stock and dispensing

The CARE server requires a live Odoo reservation before accepting a preparation, direct dispense or internal dispatch. It checks the lot again at handover. The worker completes the assigned move after the CARE transaction commits. If the worker is late, the units remain reserved. A cancelled preparation becomes available again after release and refresh.

| Exercise | What happened |
| --- | --- |
| Two strips of ten | CARE published the product definition. The Odoo receipt supplied one CARE Product with the manufacturer’s lot, expiry and 20 loose tablets |
| Ward and patient each seek 14 of 20 at once | One request obtained a reservation. Six remained free. A counter with a stale balance could not issue seven or dispatch seven |
| Two counters attempt a final fill for the same medication request | One succeeded and one was refused. CARE made one reservation call, even though the counters used different shelves |
| Odoo unavailable | CARE refused new dispensing, handover of an existing preparation and ward dispatch. A preparation retained the original hold while offline |
| Local write rolls back after assignment | Reconciliation detected both abandoned patient and transfer holds. It released only holds without a corresponding CARE document or event |
| Repeated completion and cancellation | Duplicate delivery kept the original move ID. A preparation held three units, completion left 17 free and reversal restored 20 |
| Returns still awaiting confirmation | A pending return could not finance another dispense. A second valid preparation could still be handed over without deducting the credit twice |
| Clinical and custody rules | Stopped or wrong-patient requests, a missing substitution reason, an unauthorized receipt and a dispatcher receiving their own order were blocked |

### A transfer across three counters

The [live supply exercise](../tests/automatic_supply.py) uses the CARE API, local Odoo HTTP endpoints, and the stock worker. All counts below are loose units of one batch. Columns show free stock plus assigned stock. The damaged selection is a test of the refusal path. Never relabel damaged stock as usable.

| Stage | Central | Ward | Emergency | Held |
| --- | ---: | ---: | ---: | ---: |
| Purchase receipt | 20 | 0 | 0 | 0 |
| Failed offline dispatch | 20 | 0 | 0 | 0 |
| Dispatch five after reconnecting | 15 | 0 | 0 | 5 |
| Abandon and release | 20 | 0 | 0 | 0 |
| Dispatch six to ward. Reject damaged receipt | 14 | 0 | 0 | 6 |
| Another user confirms a normal receipt | 14 | 6 | 0 | 0 |
| Dispatch two from ward to emergency | 14 | 4 | 0 | 2 |
| Confirm the second receipt | 14 | 4 | 2 | 0 |
| Reverse both unused deliveries in reverse order | 20 | 0 | 0 | 0 |

## Cashier and ledger

A four-unit dispense generated a CARE charge item linked to the patient, encounter, account and service. Draft invoices stayed in CARE. An issued invoice carried the CARE charge identifier, account and facility to Odoo. No second stock issue was created by billing. In the basic exercise four units at 2.10 produced an 8.40 charge, a separate rounding adjustment of −0.40 and an 8.00 invoice. One payment and a full refund restored stock from six to ten units.

### Discounted sale and partial returns

The separate cashier fixture uses a 20% discount, 10% sales tax and whole-unit invoice rounding. The amounts below are in the test company's currency. A negative number represents a credit to the patient. This example uses a generic sales tax. The India add-on has separate tests.

| Document | Base | Discount | Tax | Rounding | Total | Settled by |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| Four-unit sale | 10.00 | −2.00 | 0.80 | 0.20 | 9.00 | 5 cash less 2 change, plus 6 bank |
| Return one | −2.50 | 0.50 | −0.20 | 0.20 | −2.00 | 2 cash out |
| Return three | −7.50 | 1.50 | −0.60 | −0.40 | −7.00 | 7 cash out |
| Net | 0 | 0 | 0 | 0 | 0 | No open receivable before the cancellation drill |

The independent [ledger check](../tests/check_cashier_ledger.py) found three posted documents, four reconciled payments, seven balanced journal entries and zero net receivable. It checks charge identifiers, signed sales, tax and rounding, the journal type, receivables, debit and credit equality and reconciliation. Replays and rejected submissions created no extra charges or receipts.

- The connector checks applied line subtotals, gross and total tax before final cash rounding. A 2.51 unit price in place of 2.50 could leave the same final 9.00. The wrong line must fail.
- A second invoice cannot post the same CARE charge. A cancelled, unpaid invoice can be corrected and reissued. The cashier cannot edit the tender or change given on an exported receipt.
- When a second partial credit would exceed the original invoice after rounding, CARE holds it for review. A return can already have been recorded in stock. Resolve billing against the same order.
- If the catalog changes before a return, the credit note must still agree with the original charge. Reconcile quantity, price, tax and discounts with billing before refunding.
- The test deliberately attempts to cancel a reconciled bank payment. Odoo retains the reconciliation and CARE marks the cancellation for review. In a separate recovery drill on the test copy, an accountant removed the 6.00 bank match. Two cancellation retries returned the same cancelled payment. Odoo retained the original cash 3.00 and reopened a 6.00 receivable. The [accounting procedure](community.md#check-an-invoice-from-the-pharmacy) explains how to resolve it.

### India localization

The Odoo India tests used a registered Gujarat test company with explicit patient location. A 200 taxable sale posted 10 of GST as two 5 components. A 100 partial credit reversed 2.50 per component. The interstate case posted 10 of IGST. Tests checked journal balance and the state used for supply. The hospital is responsible for the source of patient state and the tax and exemption assigned to each service.

## Verification

| Check | Result for 0.6.0 |
| --- | --- |
| Packaged Odoo add-ons | 97 passed with no failures or errors |
| CARE plugin on PostgreSQL | 167 passed. The five tests requiring a live Odoo instance ran separately |
| CARE with local Odoo over HTTP | Seven passes across the five live tests, a second inventory configuration and the three-store exercise |
| CARE frontend | Six policy tests and the full TypeScript check passed |
| Upgrade from 0.5.1 | Applied `0009_dispense_reservations`. Django detected no missing migrations |

- [Pharmacy API](../care_plugin/src/care_odoo_community/tests/test_pharmacy_api.py) uses non-administrator CARE roles, PostgreSQL transactions and simulated Odoo acknowledgements. Separate Odoo sessions exercise actual competing assignments, completion, release and recovery.
- [Live receiving and billing](inventory-care.md) uses HTTP against local Odoo. The rehearsal runs stock-only and paired configurations, partial returns, payments, refunds, catalog updates, cancellation, history and document links. Direct worker calls check post-commit work without depending on scheduler timing.
- [Odoo inventory tests](../care_inventory/tests) exercise packs, expiry, removal, recalls, damage, repeated receipts, vendor returns, native movement protections and revaluation. [Connector tests](../care_connector/tests) cover service and accounting identities, links, company scope and rounding.
- The browser walkthrough uses the actual CARE frontend with simulated API responses. It shows a separate ward moving from 12 to 15, stock freshness, dispatch and receipt roles, quarantine instructions, the medication guard, purchasing restrictions and the fallback for sites without the extension.

### Install the companion CARE frontend

The standard CARE frontend owns the inventory and billing screens. The release includes a companion patch for `ohcnetwork/care_fe` at `b88e9ff9e5397c26a69dbecada8bb844e21ca46d`. In that checkout, run `git apply --check /path/to/care-inventory-frontend-0.6.0.patch`, then `git apply /path/to/care-inventory-frontend-0.6.0.patch`. Build and deploy using the site's frontend workflow. If the changes from local commit `512ac10f0` are already present, skip this step.

The frontend reads the private location status endpoint with the signed-in user's permissions. A missing plug keeps native inventory available. The server enforces reservations, authorization and invoice checks independently of the browser.

After a timeout, check the patient's existing orders before starting another checkout. Retries in the open checkout reuse the same order identifier. Reloading the page, switching patients or switching stores starts a new checkout. Staff must check earlier partial fills before issuing more units.

## Pilot checklist

1. Rehearse the [paired upgrade](upgrade.md) on copies of both databases. Resolve pre-upgrade preparations, duplicate charge references, open movements and outstanding payment exceptions.
2. Exercise a real queue and scheduler, network outages, expected counter traffic, two staff logins per transfer, and all operating shifts. Check the original event before retrying. A saved preparation remains assigned until explicitly completed or released.
3. Agree on prescription-only and approved nonprescription products. CARE has no structured total prescribed quantity in the medication request used here. Pharmacists must verify quantities, partial fills, substitution authority, controlled-drug requirements and physical handover. A separate new order can represent another supply. Reusing the order key is essential on retry.
4. Keep one CARE database paired to its Odoo company. Never connect a test restore to live Odoo. Investigate mismatches, uncertain custody or [a recall after handover](inventory-care.md#when-a-lot-becomes-unavailable-after-handover) with the responsible manager.
5. Verify each registration's tax chart, place of supply, exemptions, HSN/SAC, tax rounding, journals and cash controls with the hospital accountant. Check cumulative rounding on partial returns, currency displays, closing balances and the actual bank statement. Local tests do not establish statutory compliance.
