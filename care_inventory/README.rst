CARE Pharmacy Inventory
=======================

Install this module on Odoo Community 20 together with CARE Connector and
the companion Python plugin on CARE. The service user needs Inventory
user access and the CARE integration group. Inventory administrators
configure the mappings under CARE Pharmacy.

1. Choose an internal dispensing location dedicated to CARE.
2. Enter its CARE facility and location UUIDs under Dispensing locations.
3. Under Products and lots, pair an Odoo variant and its lot with the CARE
   Product UUID. Check units and lot numbers and select the dispensing
   locations. Confirm the mappings before saving.
4. Use Unmapped stock on the location list to review new receipts and
   open a prefilled product and lot mapping.
5. Complete a receipt or transfer in Odoo. In CARE, enable inventory sync,
   run the first synchronization and compare physical and available stock.
6. Inspect Dispensing history after a CARE issue and a patient return.

Set the company's CARE web address in Settings under CARE to open the
corresponding inventory summary, product or order from CARE Pharmacy.
Linked Odoo stock moves also open their CARE orders. Staff need access
to the destination in CARE. Upgrade the Odoo add-ons before updating
the CARE workers to send return order UUIDs.

Read the repository's docs/inventory-care.md before cutover. It covers
configuration, prerequisites, recovery, limitations and a live test.
The inventory API never needs the patient's identity.
