# Connect a CARE dispensing store to Odoo

Use one Odoo database and one service user's default company per CARE plugin configuration. The company may supply several CARE facilities. Reserve each mapped Odoo internal location for dispensing. Odoo handles purchases, supplier receipts, transfers, adjustments, reservations and supplier returns. CARE records clinical dispenses and patient returns.

## Before connecting

1. Install `care_inventory` in Odoo. Give the integration user CARE integration and Inventory user access in the company that holds stock. Use an inventory administrator for mapping.
2. In CARE, choose an active location with inventory usage **Store**. Use a dedicated empty store or finish outstanding orders and reconcile existing CARE balances to zero before cutover. A store becomes Odoo-managed when its first batch is imported. Other stores retain native CARE behavior.
3. For each batch, identify its existing, active CARE **Product** and its facility. A Product Knowledge record identifies a type of medicine. The Product identifies the actual batch. Use the Product UUID, distinct from the charge item definition and Product Knowledge UUIDs. Keep the appropriate dispensing charge item definition on the Product. Optional billing sync records that charge as a service in Odoo. Only the inventory movement changes stock.
4. Under **CARE Pharmacy → Dispensing locations**, map the CARE facility and store UUIDs to a company-owned internal location. In **Products and lots**, map each CARE Product UUID to one storable variant and its exact lot, and select every dispensing location for that batch. The lot number must match CARE's batch exactly. For an untracked variant leave the lot blank on both sides. Serial numbers are unsupported.
5. Confirm that one Odoo stock unit equals one CARE dispensing unit. Configure purchase packs and conversions in Odoo. CARE shows only available whole units, rounded down. Stock in other bins, child locations, packages, consignment or existing reservations is unavailable to this integration.

### Open a record in CARE

Set **Settings → CARE → CARE web address** for each Odoo company. Use the staff web app address, such as `https://care.example.org`. Leave it empty to hide the links. Staff sign in to CARE with their own accounts and need permission to view the destination.

Use **Open in CARE** from the following Odoo screens.

| Odoo screen | CARE destination |
| --- | --- |
| Dispensing locations | The location’s inventory summary |
| Products and lots | The mapped batch’s Product record |
| Dispensing history or the linked stock move | The dispense order for an issue or cancellation, or the return order for a patient return or reversal |

Open a return in **Dispensing history** to see the original dispense as well. A return that spans several dispenses has one entry per allocation, all linked to the same return order. Older events without a return order ID link to the original dispense. CARE resolves the dispense to its current order. A historical dispense without an order has no order page in CARE. The optional **CARE order** column in the stock moves list is hidden by default.

For an existing deployment, upgrade the Odoo `care_connector` and `care_inventory` modules before updating CARE workers. Older Odoo versions reject the additional return order field.

### Review a new receipt

After receiving or transferring a new lot, open **CARE Pharmacy → Dispensing locations → Unmapped stock** as an inventory administrator. Review the shelf, product, lot and reservations. Choose **Link to CARE** to prefill the mapping. Confirm the dispensing unit and the CARE Product UUID before saving. If the batch is already linked at this facility, open the existing mapping and add the shelf to its dispensing locations. The review action leaves all stock quantities unchanged. Suspended links remain mapped and continue reporting zero.

## Start synchronization

Enable `CARE_ODOO_INVENTORY_SYNC=true` on CARE web, worker and Beat processes. Use the same connection settings on all of them. While stock work is paused, apply migrations and check the first import.

```bash
python manage.py migrate
python manage.py sync_odoo_inventory
```

Start the CARE Celery workers and one Beat scheduler. Every minute the plugin retries pending movements, then fetches a complete stock snapshot. The command above also runs this cycle on demand. The default `CARE_ODOO_STOCK_MAX_AGE_SECONDS=300` blocks new dispenses when the last accepted snapshot is more than five minutes old. Set a positive limit above the normal refresh interval.

Odoo supplies expiry timestamps when present. A missing Odoo expiry leaves the CARE date in place. Expired or suspended stock and mappings missing from a complete response have zero usable stock. Invalid snapshots are rejected together. A source with no mappings sends an empty list. Check that the command refreshed the expected number of batches and locations before resuming dispensing.

## Acceptance check

1. Receive ten units against an Odoo purchase and transfer six to the mapped shelf. Run the sync command and check that CARE has six. Reserve two in Odoo and repeat. CARE should show four.
2. Dispense two in CARE. Confirm that the balance drops to two, the committed dispense has one matching Odoo stock movement, and a second sync leaves the balance unchanged.
3. Return one usable unit to the original CARE store for that patient and batch. After sync the balance should be three. Reverse that return before cancelling the original dispense. Verify that the linked movements restore the original four units.
4. Transfer the remaining available stock out of the shelf in Odoo. Confirm zero availability in CARE and verify that a native purchase or transfer to the managed store is rejected.

## Reconciliation and recovery

CARE consumes inventory when a dispense first enters any non-cancelled status, including preparation. Finishing preparation does not issue stock twice. Cancelling restores the original issue. CARE patient returns specify a patient and batch. The plugin allocates completed return lines to that patient's completed, outstanding dispenses at that store, oldest first. Partial and multiple returns are supported. A return spanning issues generates one movement per allocation. Reversing the return reuses the exact allocations. Resolve historical returns from before cutover separately. Only returns marked in normal condition can replenish stock. Follow local policy for quarantine and disposal of items unsuitable for dispensing.

Each CARE stock change is saved with its outgoing movement in the same database transaction. The worker runs after commit. A rollback saves neither. CARE sends movement and dispense identifiers, the return order UUID when available, quantity, and facility, store and Product UUIDs. The inventory API receives no patient identifiers. Retried events keep their identifiers. Preserve the `StockMove` history for future reversals.

Synchronization is asynchronous. There is no cross-system transaction or real-time stock reservation. Avoid competing withdrawals at dispensing locations. A failed movement blocks subsequent movements of that item and further dispensing until resolved. Pending credits cannot fund another dispense. A stale or concurrent snapshot cannot overwrite an unacknowledged issue.

When the command reports pending moves, check the worker logs for the local stock movement ID. Inspect pending rows in the CARE Django shell.

```python
from care_odoo_community.models import StockMove

for move in StockMove.objects.filter(sent_at=None).order_by("id"):
    print(move.pk, move.event_id, move.stock_id, move.quantity, move.created_at, move.failed_at)
```

Look up the event under **CARE Pharmacy → Dispensing history**. Verify the service user's company, permissions, mapping, lot, unreserved quantity and network. Reconcile discrepancies against physical stock in Odoo and rerun the command. Never mark a move sent by hand or repost a failed issue under a different ID. Before disabling the integration, suspend the Odoo mappings, drain pending movements, confirm zero CARE availability, and plan a separate native stock cutover. Turning off the plugin does not create a native CARE delivery history.

## Run the optional HTTP integration test

This writes a real purchase receipt and stock movements. Use a disposable local Odoo instance with its database filter restricted to `livestock`. Supply the same test-only `CARE_ODOO_USERNAME` and `CARE_ODOO_PASSWORD` in both shells. From the add-ons repository, with the add-ons path configured, run the following once.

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
