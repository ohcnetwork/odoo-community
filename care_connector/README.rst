CARE connector for Odoo Community 20
=====================================

Install ``packaging>=23`` and ``pydantic>=2.7,<3`` in Odoo's Python
environment. Install the ``care_odoo_community`` plugin in CARE.
This add-on provides the service identity, catalog and customer billing API
used by other CARE add-ons. Keep purchasing, receiving, vendor bills,
delivery and inventory adjustments in Odoo. Install ``care_inventory``
for dispensing. Billing is optional and does not move stock.

Connect a service account
-------------------------

Use a dedicated Odoo internal user with one company. Give it the
``CARE integration`` group under Accounting. Odoo authenticates each
request using HTTP Basic authentication over HTTPS. Use an Odoo
read/write API key with RPC access as the password where available.
Rotate the key in Odoo and the CARE deployment together. Keep headers,
request bodies and query strings out of proxy logs.

Restrict the service to the Odoo database and company associated with
this CARE deployment. Configure the reverse proxy and Odoo database
filter to select a single database. A request always uses the service
user's primary company. Odoo's normal login, employee invitations and
password management stay in Odoo. An administrator can set an existing
user's CARE user ID under Access Rights for cashier or employee attribution.

Grant additional groups only for enabled features.

* Catalog sync requires ``product.group_product_manager``.
* Inventory requires ``stock.group_stock_user``.
* Billing requires ``account.group_account_invoice``,
  ``product.group_product_manager`` and ``base.group_partner_manager``.
* Staff synchronization requires ``hr.group_hr_user`` and ``care_hr``.

Open records in CARE
--------------------

Under Settings → CARE, enter the staff-facing CARE web address for this
company, for example ``https://care.example.org``. Use the web application
root, without API paths, credentials, query strings or fragments. Local
development also supports HTTP on loopback. Staff use their own CARE
sessions and permissions.

* Open an invoice, credit note or payment and choose **Open in CARE**.
  **View billing account** opens the account for the same facility.
  Use the CARE invoice number, payment reference or CARE ID to search.
  You can show the CARE link column in the invoice and payment lists.
* Patient contacts open their CARE profile. The catalog sync links
  service products and categories to the corresponding facility settings.
* The pharmacy add-on links stock moves and dispensing history to CARE.

The server builds links from the company's current address and source
identifiers. Updating the address updates existing links. The connector
accepts no target URL in a billing request. Missing information hides the
link. Run ``python manage.py sync_odoo_history links --facility UUID`` in CARE
to preview earlier acknowledged invoices and payments. Add ``--apply`` to
fill missing references. The command never issues or cancels a document.

Configure billing
-----------------

1. Select the company's fiscal localization and verify that CARE and
   Odoo use the same currency. Map the CARE journal code on exactly one
   cash journal and one bank journal. Give each direction one untagged
   manual payment method. Assign card and debit codes on separate bank
   method lines for receipts and refunds as needed.
2. Configure sales taxes with the same name and percentage in CARE and
   Odoo. Verify tax inclusion and invoice rounding against sample bills.
   Set optional company rounding under Settings → CARE. For India,
   install ``care_l10n_in`` and configure GST there.
3. Install ``account_discounts`` to report individual discount groups.
   The connector uses Odoo's native line discount even without that
   add-on. Multiple discounts on a charge contribute to one percentage.
4. For cashier sessions, install ``cash_denomination``, configure each
   counter with its CARE facility and location UUIDs, and enable
   ``CARE_ODOO_CASH_SESSIONS``. Cashiers must open the matching session
   before collecting cash.
5. Enable ``CARE_ODOO_BILLING_SYNC`` only after testing a patient invoice,
   payment, refund and cancellation in a staging database.

API behavior
------------

An authenticated GET to ``/api/care/status`` returns the service company's
configuration, enabled capabilities and mapped batch count. Run
``python manage.py check_odoo_sync`` on the CARE server to combine this
with queue and stock freshness checks.

POST JSON to these paths using the paired CARE plug. Requests use stable
CARE IDs and YYYY-MM-DD dates. A successful response contains ``success``
and the named object with an integer Odoo ``id``. The service never returns
a patient profile.

====================================  ==========================================
Path                                  Operation
====================================  ==========================================
``/api/add/category``                 Synchronize a company product category
``/api/add/product``                  Synchronize a charge as a service product
``/api/add/partner``                  Synchronize an explicitly selected partner
``/api/account/move``                 Post a customer invoice or credit note
``/api/account/move/return``          Cancel an unpaid customer document
``/api/account/move/payment``         Register a payment or patient advance
``/api/account/move/payment/cancel``  Cancel an eligible patient payment
``/api/care/billing/link``            Fill missing CARE document references
====================================  ==========================================

Invoices must match the CARE total at Odoo currency precision. An explicit
payment target must identify a posted document for the same patient and
direction. Omit the target only for a genuine advance. Resolve reconciled
payments in Odoo before attempting any cancellation. Replaying an
identical active document returns its existing ID. A changed payload with
the same ID requires manual review. Before retrying, correct the Odoo
configuration or reconcile the records with an accountant. Never change
the CARE ID to force a retry.

Upgrading
---------

Back up and rehearse on a copy first. Reconcile historical records before
enabling writes. Assign shared CARE-linked categories, contacts and service
products to the correct company and resolve duplicate identifiers. Keep
stock products separate from single-variant billing services. Reconfigure
each company's rounding and journal codes. Old documents without a saved
request fingerprint require manual reconciliation. Exporting them again
or attempting an API cancellation is blocked.
