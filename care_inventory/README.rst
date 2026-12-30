CARE Pharmacy Inventory
=======================

Create dispensing stores and Product Knowledge in CARE. Purchase, receive
and reconcile stock in Odoo Community 20. CARE imports the available
whole units for each batch and sends clinical issues and patient returns
to Odoo. New stores and lots need no manual identifier entry.

Connect the pharmacy
--------------------

1. Install CARE Connector and CARE Pharmacy Inventory in Odoo. Give the
   service account CARE integration and Inventory user access in one
   company. Enable Storage Locations, Units of Measure & Packagings,
   Lots & Serial Numbers and Expiration Dates.
2. Set the company's CARE web address under Settings → CARE. Choose the
   Receiving warehouse if the company has several warehouses.
3. Review all active CARE stores before enabling sync. Each eligible
   store gets its own Odoo shelf and receipt operation. Existing links
   reuse their shelf. The sync skips stores with nonzero native balances
   or open orders and checks them again on subsequent runs.
4. Create active global or facility-specific Product Knowledge in CARE.
   Set the base unit system and code. Each definition gets a single
   lot-tracked Odoo variant. Verify the dispensing unit on its CARE tab.
5. Install the companion CARE plugin 0.6.0 and apply its migrations. Set
   ``CARE_ODOO_INVENTORY_SYNC=true`` or enable paired mode on CARE web,
   workers and Beat. Run ``python manage.py sync_odoo_inventory`` and
   ``python manage.py check_odoo_sync``. Start the workers and one Beat
   scheduler for the one-minute refresh cycle.

Receive and dispense
---------------------

* Under CARE Pharmacy → Dispensing locations, find the receiving operation
  for the store. Select it in Deliver To on the Odoo purchase order, or
  receive centrally and transfer the stock to the exact shelf.
* Configure supplier packs in Odoo. Count stock in individual dispensing
  units. Validate the receipt with the manufacturer's lot and expiry.
  Reservations, physical packages, consignment and other shelves are
  excluded from the available quantity.
* Check Products and lots after the next sync. CARE creates the Product
  for each new batch and updates the store balance. An automatic batch
  with no future expiry has zero availability. Odoo removal dates stop
  dispensing even before expiry. Assign a charge separately
  in CARE when billing is required.
* The first save of a patient issue in CARE reserves the exact loose units
  in Odoo. Handover completes the same move. Cancelling a preparation
  releases it. Odoo must be reachable to prepare or hand over stock.
* Record normal-condition patient returns in CARE. View the
  Odoo movements in Dispensing history. Open in CARE links to the source
  order using the staff member's own CARE permissions.
* For internal deliveries between linked CARE stores in one facility,
  dispatch requires an immediate Odoo reservation for the exact lot and
  quantity. See the assigned move in Store transfers. Accepting a delivery
  completes that move. Cancelling before receipt releases it. CARE credits
  the receiving or sending store after confirmation and refresh. Reverse a
  completed transfer only when the original quantity is still available.

Once a store connects, use Odoo for supplier receipts and for new batches
in that facility. Preserve existing explicit mappings and movement history.
Upgrade Odoo before the companion CARE plugin. Read ``docs/inventory-care.md``
and ``docs/upgrade.md`` in the repository for cutover, recovery and acceptance
tests. The inventory API uses no patient identifiers.
