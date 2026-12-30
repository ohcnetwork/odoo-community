# Connect a CARE dispensing store to Odoo

Create the **Product Knowledge** and dispensing store in CARE. Buy and receive stock in Odoo. The next inventory sync creates the CARE **Product** for the received lot and updates the quantity available at each store. New stores, products and batches require no manual UUID entry.

| Task | Where to perform it |
| --- | --- |
| Define a medicine or consumable, its base unit and facility scope | CARE Product Knowledge |
| Configure suppliers, pack conversions, purchases, receipts, reservations, adjustments and supplier returns | Odoo |
| Dispense to a patient, accept a usable patient return or cancel an issue | CARE |
| Move stock between two linked stores in one facility | Start in CARE or complete an internal transfer in Odoo. Record the movement in one system only |
| Replenish a store from a warehouse | Odoo internal transfer to the exact dispensing shelf |
| Set the charge for a batch | CARE Product → Charge Item Definition |

## Before connecting

1. Pair one CARE installation with one Odoo database and one service user's default company. That company may serve multiple CARE facilities. Check [upgrade steps](upgrade.md) before changing a live installation.
2. Install **CARE Connector** and **CARE Pharmacy Inventory** in Odoo Community 20. Grant the service user **CARE integration** and **Inventory / User** in the stock company. Enable **Storage Locations**, **Units of Measure & Packagings**, **Lots & Serial Numbers** and **Expiration Dates** in Inventory settings. The Compose bootstrap configures these features.
3. In **Settings → CARE**, set the staff-facing **CARE web address**. If the company has multiple warehouses, select its **Receiving warehouse**. With one active warehouse Odoo can choose it automatically. This setting determines where Odoo creates new shelves.
4. Review **all facilities** before enabling sync. Each pass connects every active CARE location with inventory usage **Store** in a non-deleted facility, except stores with a nonzero native balance or an open request or delivery order. Resolve those orders and reconcile physical stock before cutover. Skipped stores are reconsidered on later passes.
5. Create active Product Knowledge records in CARE. Set the correct product type, facility scope and base unit, including the coding system and code. Use a global definition for a product shared across facilities. A facility-specific definition supplies only that facility.

**Plan the switch at facility level.** A connected store blocks CARE supplier receipts even before its first lot arrives. Once a facility has a connected store, create new batches through Odoo for that facility. An unconnected store can still use native CARE orders for existing products. Do not move stock between a native and a connected store through CARE.

## Start synchronization

Install the [CARE server plugin](../care_plugin/README.md). Set `CARE_ODOO_INVENTORY_SYNC=true` for inventory alone, or `CARE_ODOO_PAIRED=true` for inventory, service catalog and billing together. An explicit inventory flag overrides paired mode. Use the same configuration on CARE web, workers and Beat. Pause stock activity during the first reconciliation.

```bash
python manage.py migrate
python manage.py sync_odoo_inventory
python manage.py check_odoo_sync
```

Check the reported counts for connected and skipped stores, published definitions, sent moves and refreshed stock. Verify the expected destinations under **CARE Pharmacy → Dispensing locations**. Each new store gets its own internal shelf and receipt operation. The **Deliver to** column identifies the operation. An existing store mapping keeps its original shelf.

In **CARE Pharmacy → Product Knowledge**, open the Odoo product's **CARE** tab and verify **One stock unit**, product type, facility and active status. Each active Product Knowledge definition produces one lot-tracked stock variant. The inventory sync also finds existing definitions and missed edits. Use `python manage.py sync_odoo_knowledge` to publish definitions alone. `sync_to_odoo products` handles billable services separately.

Run CARE workers and one Celery Beat scheduler. Every minute the inventory task checks stores and Product Knowledge, retries stock movements and requests a complete stock snapshot. Run `sync_odoo_inventory` for the same cycle on demand. A successful empty-store setup can have zero batches.

## Purchase and receive a lot

1. In Odoo **Purchase**, select the synchronized stock product. Check its **CARE** tab if names are similar. Keep one stock unit equal to one CARE dispensing unit. Configure the supplier's purchase pack in Odoo, for example one strip of ten tablets.
2. On the purchase order, select the matching **CARE · …** receipt operation under **Deliver To**. Confirm the order. For central receiving or inspection, use the warehouse's normal receipt process and then transfer approved units to the exact CARE shelf in Odoo.
3. On receipt, check the actual quantity, enter the manufacturer's lot number and expiry for each batch, then validate. Confirm the final destination and unpack physical Odoo packages at the dispensing shelf. A purchase order alone adds no available stock.
4. After the next sync, check **CARE Pharmacy → Products and lots** and the store's CARE inventory summary. The connector reuses the same CARE Product for subsequent receipts of that variant and lot in the facility. Stock at a second shelf gets its own balance for the same batch.
5. For billable dispensing, assign the appropriate Charge Item Definition on the CARE Product. The stock import supplies no selling price or charge. A billing service and a stock variant have separate purposes. Posting an invoice does not issue inventory again.

### Returning goods to a supplier

Open the validated receipt in Odoo and use **Return**. Confirm the actual lot, purchase unit, quantity and vendor destination before validating. Check both the purchase order's received quantity and the loose balance after sync. Returning one box of twelve from a receipt of two boxes should leave one box received and twelve units available if none have been used. If the destination is the same shelf, stop and review the return operation type.

### What CARE can dispense

- Only loose, company-owned stock on the exact shelf counts. Odoo subtracts reservations. Consignment, stock in physical packages and quantities in other bins or child locations are excluded. CARE rounds available quantities down to whole units.
- Automatically linked batches require an active product and definition, an eligible store and a future expiry. A missing or elapsed expiry makes the lot unavailable. Verify the printed expiry in Odoo even when a default is shown.
- An earlier Odoo **Removal Date** also stops new issues and transfers. CARE keeps the original expiry and checks the last synchronized removal time on each issue, dispatch and receipt. A changed date or recall in Odoo reaches the CARE counter on the next successful refresh. Quarantine the physical stock immediately.
- Suspended stores or batches report zero. A complete snapshot also removes availability for previously managed items it no longer contains. A conflicting facility, unit, duplicate batch or lot mismatch rejects the snapshot together. The last accepted balance eventually becomes stale.
- New dispenses and transfer dispatches require fresh stock. `CARE_ODOO_STOCK_MAX_AGE_SECONDS` defaults to 300 seconds. Keep it above the normal refresh interval. Failed movements block further issues against the affected balances. Unconfirmed return credits cannot fund another issue.

Use CARE to rename or retire a definition. Retirement preserves the Odoo variant and history. The facility, product type, base unit system and code of a synchronized definition are fixed. A different unit requires a separate definition. Keep linked stores and lots in place. Use Odoo to correct stock or expiry, and suspend a link when dispensing must stop. CARE rejects direct changes to managed balances and batch identity.

## Internal transfers in CARE

Use two distinct, active, connected stores in the same facility. For movements outside that route, use Odoo. In **CARE Pharmacy → Store transfers**, check the stock status and use **Open in CARE** to find the original order. Manage these moves through CARE.

| Stage | Effect on availability |
| --- | --- |
| Request | Request the matching Product Knowledge from the supplying store. A request alone moves no stock |
| Dispatch | In the source store's **Internal Transfers → To Dispatch**, select the actual batch and a whole-unit quantity. Saving the line starts the hold even while the order header says **Draft**. CARE waits for Odoo to reserve the exact loose units on that shelf and lot. Dispatch succeeds only when the entire quantity is assigned. Both systems immediately exclude those units from availability |
| Receive | In the destination's **To Receive**, accept usable stock in normal condition. CARE queues completion of the same reserved Odoo move for each accepted line. The destination receives credit only after Odoo confirms the movement and CARE refreshes its snapshot |
| Cancel before receipt | CARE queues cancellation of the assigned move. The stock stays at the source and becomes available in CARE after Odoo confirms release and the next refresh runs |
| Reverse after receipt | Wait for confirmation and a fresh destination snapshot. The full quantity must still be available in the original batch. Reversal debits the receiving store and queues the reverse Odoo move. The original store regains availability on refresh |

If Odoo is unreachable, stock is short, or earlier CARE withdrawals are still pending, keep the goods at the source. Check the delivery status and refresh inventory before trying again. Never issue goods on an unconfirmed dispatch. CARE keeps both store balances locked during the reservation call. The reservation stays assigned through refreshes and does not expire on a timer.

Cancel and recreate a line to change its route, quantity or batch. Resolve damaged goods in Odoo. A delivery that already generated an internal movement must never be entered again as a separate Odoo transfer.

## Dispensing and patient returns

Choose a dispense order for the same patient, facility and dispensing location. CARE also checks a replacement order. For a dispense with a medication request, the request must be active, match the patient and encounter, and permit dispensing. Where a product is specified, record any authorized substitution with its type and reason. The plugin rechecks the request and batch dates when completing a prepared dispense. If the request was withdrawn, cancel the preparation. It will reverse the issue through the stock queue.

CARE still supports issues without a medication request, including consumables. A recorded substitution documents the change. It cannot establish clinical equivalence or approval. Retain a pharmacist's control over prescription checks, repeat fills, quantities and handover.

**Downtime.** Patient issues use a local deduction and a queued Odoo movement. CARE can accept an issue against a fresh balance before an outage or an external withdrawal is detected. After the worker marks a failed posting, further issues on that balance are blocked. Stop parallel withdrawals from the shelf, check the queue and reconcile with Odoo before resuming. Retry the queued event once connected. Entering a new dispense for the same handover would issue it twice.

CARE deducts stock on the first non-cancelled dispense, including preparation. Completing preparation does not issue it again. To correct the patient, batch, location or quantity, cancel and recreate the dispense.

Return only usable units in normal condition to the original store for the same patient and batch. CARE allocates each completed return to outstanding completed dispenses, oldest first. A return spanning several dispenses generates one movement per allocation. Reversals reuse those allocations. Reverse any patient returns before cancelling the original issue. Reconcile pre-cutover returns separately. Follow local policy for quarantine and disposal.

### Open a record in CARE

With the company's **CARE web address** configured, use **Open in CARE** in Odoo. Staff sign in with their own CARE permissions.

| Odoo screen | CARE destination |
| --- | --- |
| Dispensing locations | Location inventory summary |
| Products and lots | CARE Product for the batch |
| Product Knowledge, for a facility definition | CARE clinical definition |
| Dispensing history, Store transfers or the linked stock move | Dispense order, patient return order or internal dispatch delivery |

A return in **Dispensing history** also links to its original dispense. Older events without a return order ID link to the dispense. An orderless historical dispense has no order page. The **CARE order** column on stock moves is optional.

## Acceptance check

Use fictional data, two empty connected stores in one facility and a new definition. Run `sync_odoo_inventory` after each stock change or wait for the scheduled refresh.

1. Receive two strips of ten in Odoo. Verify twenty loose units in the first CARE store. Reserve two in Odoo and verify eighteen. Release the reservation and verify twenty.
2. Dispatch three in CARE. Before running sync, verify the assigned Odoo move, three reserved units, seventeen free at the source and zero at the destination. Verify that an issue of eighteen fails. Refresh and check that seventeen are still free. Complete receipt. Confirm the same Odoo move is done and three are available at the destination after refresh. Repeat sync and verify both balances stay unchanged.
3. Reverse the unspent transfer after confirmation. Confirm twenty and zero. Dispatch three again and cancel before receipt. Verify the reservation clears and twenty units become available again. Dispense four in CARE. Verify sixteen units and a single Odoo issue.
4. Return one usable unit and verify seventeen. Reverse the return and cancel the issue. Check that both systems show twenty. Suspend the batch and confirm zero available after refresh.
5. Check that CARE rejects a supplier receipt at the linked store. Run `python manage.py check_odoo_sync --json` and verify the expected company, empty queues and fresh stock. Compare physical counts by shelf and lot before reopening.

## Reconciliation and recovery

Dispatch is synchronous. Receipt, cancellation, reversal and patient movements use a queue saved with the CARE transaction. Workers send them after commit. A failed movement blocks later movements on the affected stock, including both sides of a transfer. An unacknowledged movement prevents a snapshot from overwriting those balances. The inventory API uses store, product and event identifiers without patient identifiers.

A stock snapshot already excludes assigned units. CARE checks open deliveries against Odoo's reservation IDs, lots, quantities, routes and orders. A missing or inconsistent reservation makes the source batch unavailable in CARE. Check both records and the sync logs before moving the goods. If Odoo reserved stock but the CARE transaction rolled back, reconciliation locks the source row and checks for an existing delivery or movement before queuing release of the orphaned reservation. A later confirmed snapshot restores availability. Keep one CARE database paired to the Odoo company. Never connect a restored test copy to live Odoo, as it could release a reservation whose delivery is absent from the copy.

If a store is skipped, check its native balances and unfinished orders. If a new product is missing, verify the unit system and code in CARE, the product's facility scope, the exact receipt destination, lot and expiry. A retired or draft definition that was never exported creates no Odoo variant. Correct incomplete records and rerun sync. Use the CARE Django shell to identify failed records without logging payloads.

```python
from care_odoo_community.models import KnowledgeEntry, StockMove

for entry in KnowledgeEntry.objects.filter(sent_at=None):
    print(entry.source_id, entry.revision, entry.failed_at)
for move in StockMove.objects.filter(sent_at=None).order_by("id"):
    print(move.pk, move.event_id, move.stock_id, move.destination_id, move.quantity, move.failed_at)
```

Find the event under **CARE Pharmacy → Dispensing history** or **Store transfers**. Check the worker log, permissions, exact batch, reservations and network. Reconcile physical discrepancies in Odoo and rerun the sync command. Keep the same event ID on retry. Never mark an event sent by hand. Preserve the movement history and Product Knowledge revisions for recovery. Before disabling the integration, pause writes, resolve open transfers, drain movements, suspend the Odoo links, verify zero availability in CARE and plan a separate native cutover. Disabling the plugin cannot reconstruct CARE's native delivery history.

## Existing explicit mappings

Existing location and batch links remain valid. A reused shelf may lack a dedicated **Deliver To** operation. Use an Odoo internal transfer to that shelf. Verify legacy product units and lots against the original CARE Product. An untracked legacy variant has no lot on either side. Serial numbers are unsupported. A missing legacy expiry leaves the existing CARE expiry in place.

For an existing product outside the automatic flow, an inventory administrator can review **CARE Pharmacy → Dispensing locations → Unmapped stock**. **Link to CARE** opens the legacy mapping. Verify the exact facility, CARE Product UUID, variant and lot before saving. If the batch is already linked, add the shelf to the existing mapping. This action changes no stock. For automatically synchronized products, receipt or transfer creates the link. The importer refuses to merge a different CARE Product by matching lot text alone. Reconcile duplicate historical lots before receiving new stock.

## Test automatic receiving and internal transfers locally

Use two disposable databases on the same development machine. This test creates purchase orders and stock movements in Odoo. The CARE test records roll back. Use a **fresh** local Odoo database named `careverified` with CARE Pharmacy Inventory installed, one warehouse and the inventory features above. Use the same local Odoo executable, add-ons path, user and settings file for the shell and HTTP server. The shell must be able to connect to that database independently of the CARE service account.

Run the Odoo HTTP server with that database. On the CARE side, install the matching plug, supply its test credentials, and set the port to the local server. Point `ODOO_BIN` to the absolute path of that Odoo executable or a wrapper which includes its configuration. From the CARE checkout, with `ODOO_COMMUNITY` pointing to the root of this repository, run

```bash
export CARE_ODOO_HOST=127.0.0.1 CARE_ODOO_PROTOCOL=http CARE_ODOO_DATABASE=careverified
export CARE_ODOO_INVENTORY_SYNC=true CARE_ODOO_BILLING_SYNC=false CARE_ODOO_AUTO_E2E=1
PYTHONPATH="$ODOO_COMMUNITY/tests:$PYTHONPATH" python manage.py test automatic_supply
```

The test publishes a definition and two stores, runs the [Odoo receipt fixture](../tests/receive_packs.py) for two strips of ten, and checks the new lot, expiry and 20 loose units. It tests immediate reservation, a competing withdrawal, refresh, receipt, replay, reversal, abandonment, recovery after a local rollback, two simultaneous reservation requests, dispensing and cancellation. It leaves the test lot with 20 units in Odoo.

## Run the optional HTTP integration test

This test uses an existing explicit mapping and writes a real purchase receipt and stock movements. Use the [acceptance check](#acceptance-check) above to verify automatic setup. Use a disposable local Odoo instance with its database filter restricted to `livestock`. Supply the same test-only `CARE_ODOO_USERNAME` and `CARE_ODOO_PASSWORD` in both shells. From the add-ons repository, with the add-ons path configured, run the following once.

```bash
odoo -d livestock -i care_inventory --stop-after-init
odoo shell -d livestock --no-http < tests/seed_inventory.py
odoo -d livestock --db-filter='^livestock$' --http-interface=127.0.0.1
```

From the CARE checkout with the plugin installed, use the service's local port and leave billing and HR sync off.

```bash
export CARE_ODOO_HOST=127.0.0.1 CARE_ODOO_PORT=8069 CARE_ODOO_PROTOCOL=http
export CARE_ODOO_DATABASE=livestock CARE_ODOO_INVENTORY_SYNC=true CARE_ODOO_INVENTORY_E2E=1
python manage.py test care_odoo_community.tests.test_inventory_live
```

The test verifies quantities after a purchase receipt, issue, duplicate delivery of the same event, partial patient return, return reversal and issue cancellation. A successful run restores stock to ten units. The Odoo database retains its audit trail.

### Include invoices, payments and refunds in the same test

Use the same disposable database, a generic chart with default cash difference accounts and the standard CARE whole-unit final rounding setting. After seeding, run this in the add-ons checkout to grant the local service billing access, set a fictional web address and configure rounding.

```bash
CARE_BASE_URL=https://care.example.org ODOO_BILLING=true ODOO_WHOLE_UNIT_ROUNDING=true \
  odoo shell -d livestock --no-http < docker/setup.py
```

With the Odoo server running and the same CARE test environment as above, run this from CARE.

```bash
CARE_ODOO_PAIRED=true python manage.py test care_odoo_community.tests.test_inventory_live
```

Leave the individual billing and catalog flags unset so they inherit paired mode. This run creates real test accounting entries. It publishes a service, checks the connection, dispenses four units and issues the resulting charge through the CARE billing API. It collects the rounded amount, replays the stock movement and verifies six units remain. A completed patient return generates a CARE credit note. The test pays the refund and checks that Odoo and CARE agree on ten available units. Reconciled payments stay intact. Accountants must resolve any direct cancellation request for a reconciled payment.


To test split tender, partial refunds, overpayment protection and the accounting exception for a cancelled reconciled payment, use the same disposable database with CARE Redis available and cash sessions disabled. This exercise leaves the disputed payment reconciled in the Odoo test ledger for inspection. Discard the test database after review.

```bash
CARE_ODOO_PAIRED=true CARE_ODOO_CASH_SESSIONS=false python manage.py test care_odoo_community.tests.test_cashier_live
```
