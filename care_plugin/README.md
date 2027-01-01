# CARE server plugin for Odoo Community 20

Install this Python package on the CARE API, worker and Beat scheduler. The [Odoo modules](../docs/community.md) run on the Odoo server. Use one integration per CARE deployment and Odoo company. Remove the Enterprise plug `care_odoo` before enabling this one. Running both would duplicate writes.

The integration runs on the server. Keep the standard CARE inventory, pharmacy and billing screens. The plugin returns ordinary stock and billing validation messages to staff. Operators check synchronization with `python manage.py check_odoo_sync --json`. Links to CARE appear on the corresponding Odoo documents.

## Install

Build the wheel from a reviewed checkout, place it in the CARE build context and add this entry to CARE's `ADDITIONAL_PLUGS` JSON list. Adjust the path to match the file in the CARE image. The CARE plug manager passes the package path to pip. Keep the same plug list and configuration on all processes.

```json
[
  {
    "name": "care_odoo_community",
    "package_name": "/opt/plugins/care_odoo_community-0.6.0-py3-none-any.whl",
    "version": ""
  }
]
```

Run the normal CARE plug installation step, then `python manage.py migrate` and `python manage.py check`. Use a secret store to supply credentials. Settings in the plug's `configs` take precedence over environment variables.

| Setting | Purpose |
| --- | --- |
| `CARE_ODOO_HOST`, `CARE_ODOO_DATABASE` | Required hostname without scheme, port or path, and Odoo database |
| `CARE_ODOO_USERNAME`, `CARE_ODOO_PASSWORD` | Required dedicated login and API key or service password |
| `CARE_ODOO_PROTOCOL`, `CARE_ODOO_PORT` | HTTPS and standard port by default. Reserve HTTP for local tests |
| `CARE_ODOO_PAIRED` | Enable service catalog, billing and inventory together. Each individual flag can override this default |
| `CARE_ODOO_CATALOG_SYNC` | Send service and category changes and retire withdrawn services |
| `CARE_ODOO_INVENTORY_SYNC` | Publish Product Knowledge, connect stores, import lots and exchange transfers, dispenses and returns |
| `CARE_ODOO_REQUIRE_PRESCRIPTION` | Defaults to true. Require a medication request for managed medications |
| `CARE_ODOO_NONPRESCRIPTION_KNOWLEDGE_IDS` | Comma-separated CARE Product Knowledge UUIDs approved for supply without a prescription. Empty by default |
| `CARE_ODOO_SEPARATE_TRANSFER_STAFF` | Defaults to true. Require dispatch permission at origin and another staff member with receipt permission at destination |
| `CARE_ODOO_STOCK_MAX_AGE_SECONDS` | Maximum snapshot age before blocking dispensing, default 300 seconds |
| `CARE_ODOO_BILLING_SYNC` | Send new issued invoices, completed patient payments, refunds and cancellations |
| `CARE_PATIENT_OFFICIAL_IDENTIFIER` | Optional CARE identifier configuration UUID to supply a patient reference on bills |
| `CARE_ODOO_CASH_SESSIONS` | Require cash sessions for cash payments. Enable with billing and the cash module |
| `CARE_ODOO_HR_SYNC` | Send staff and department changes and schedule aggregate workload updates |

All features start disabled. After [configuring both sides](../docs/community.md#run-care-and-odoo-together), set `CARE_ODOO_PAIRED=true` or select individual features. For example, set `CARE_ODOO_INVENTORY_SYNC=false` to postpone pharmacy cutover while syncing the catalog and billing. Cash sessions and HR always require explicit opt-in. Run CARE Celery workers and one Beat scheduler. Changing environment variables requires restarting all three processes.

## Verify the connection

Set **Settings → CARE → CARE web address** for the company in Odoo. Enter the root of the CARE web application. Odoo builds the links locally from the facility and record identifiers. Each staff member needs their own CARE permissions.

Run `python manage.py check_odoo_sync` after initial stock setup. For monitoring, use `python manage.py check_odoo_sync --json`. Check the exit code. Review service permissions, journals, accounting precision, final invoice rounding, enabled features, stock age and unsent events. Monitor pending counts even on success. This command does not contact patients or create documents.

## Operations

Follow the [dispensing store guide](../docs/inventory-care.md) before enabling stock sync. Review eligible stores across all facilities and run `python manage.py sync_odoo_inventory`. This connects empty dispensing stores and publishes active Product Knowledge with a base unit. For stores that already hold stock, `python manage.py move_stock_to_odoo` exports the balances for Odoo. [`odoo-server stock`](../docs/cloud.md#pharmacy-stock) runs every step of that. Use `python manage.py sync_odoo_knowledge` to retry definitions alone. Configure purchasing packs and receive lots with expiry in Odoo. The next stock cycle creates the CARE Product per batch. In CARE, linked stores support internal transfers within the same facility. Dispatch and the first save of a dispense require immediate assignment of all units of the exact lot in Odoo. Keep Odoo reachable. Receipt or handover completes the assigned move. Cancelling a preparation releases the hold. CARE credits stock only on a confirmed refresh. Finish existing deliveries and preparations before the [paired upgrade](../docs/upgrade.md).

The plug blocks user edits to batch identity, expiry and stock balances. It also blocks local purchasing and supplier receipts at connected stores. The protections run in CARE's model and API write paths. Limit direct database writes and ORM bulk operations to trusted maintenance code because they bypass Django signals.

To seed existing CARE charge item definitions and their categories, preview `python manage.py sync_to_odoo categories --dry-run` and `python manage.py sync_to_odoo products --dry-run`. Run both commands in that order without `--dry-run` after review. Each active definition needs one base price. Conditional taxes remain pending for review. The worker retries unsent changes every minute. You can inspect `CatalogEntry` by kind, source UUID, revision, sent time, failure time and Odoo ID. Use the same imports to reconcile after bulk edits outside the normal save path.

For [billing](../care_connector/README.rst), configure journals, payment methods, taxes and currency first. Invoices carry the patient name and UUID, optional reference, charge descriptions, prices, discounts and taxes. When CARE omits an issue date, the plugin uses the local date of issuance. Restrict access to both databases, backups and worker logs. Acknowledged billing events retain the document identifiers and discard their queued payload. No bulk history import runs on startup. Edit a posted payment by cancelling and reissuing it in CARE. Only active, complete patient payments and refunds enter the posting queue. The CARE "Credit Account" method needs a local accounting policy and has no automatic journal mapping. See [history and earlier links](../docs/community.md#existing-invoices-and-payments) for a controlled cutover.

The [cashier exercise](../docs/hospital-shift.md#cashier-and-ledger) traces dispenses through charge items, invoices, partial returns, payments and refunds. The paired integration compares applied line amounts to Odoo before final invoice rounding. It checks patient returns against the original billed dispenses and cumulative credits. Investigate a rejected credit on the same return order before paying a refund.

The billing worker processes queued documents in order for each account. It retries every minute. Run `python manage.py sync_odoo_billing` to attempt up to 100 events immediately. Unsent events cause the command to exit with an error. Check the oldest pending event for each affected account. For example, in the Django shell use

```python
from care_odoo_community.models import BillingEvent

for event in BillingEvent.objects.filter(sent_at=None).order_by("id")[:100]:
    print(event.pk, event.operation, event.document_id, event.created_at, event.failed_at)
```

Check the corresponding Odoo record, currency, configuration and access rights. Reconcile conflicts with accounting before replay. Never edit the queued identifiers, mark rows as sent manually or submit a duplicate payment. Alert on pending rows older than the normal retry interval and on failed stock or billing tasks.

Use `python manage.py sync_to_odoo list` for optional imports. Preview a specific import with `--dry-run`. The `all` selection includes the billing catalog and staff only when their features are enabled. Importing supplier contacts requires explicit selection. Staff sync creates employee records and leaves Odoo login and access management to administrators.

## Tests

From the CARE checkout, with test credentials and feature flags at their defaults, run `python manage.py test care_odoo_community`. The [live purchase and return test](../docs/inventory-care.md#run-the-optional-http-integration-test) uses a separate disposable Odoo database and explicit opt-in. Rehearse the [legacy cutover](../docs/upgrade.md) before upgrading an existing deployment.
