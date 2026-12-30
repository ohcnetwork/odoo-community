# CARE for Odoo Community 20

Maintain Product Knowledge in [CARE](https://github.com/ohcnetwork/care). Purchase and receive stock in Odoo. Dispense to patients and transfer batches between stores in CARE. The companion [CARE plugin](care_plugin) connects the two servers. For a paired deployment, set `CARE_ODOO_PAIRED=true` in CARE after configuring the [connection, catalog and inventory](docs/community.md#run-care-and-odoo-together). Set **Settings → CARE → CARE web address** in Odoo to the staff-facing CARE site.

The Compose setup includes [CARE Theme](care_theme/README.rst). Its app launcher, colours, typography and sign-in layout use the CARE design system. Odoo manages accounts, authentication and menu permissions. Select the CARE logo to return home.

For [pharmacy setup](docs/inventory-care.md), run `python manage.py sync_odoo_inventory` after enabling inventory sync. The plugin creates stock products and receiving destinations for eligible CARE stores. In Odoo **Purchase**, choose the CARE destination under **Deliver To**, enter the lot and expiry and validate the receipt. The next sync creates the CARE batch. Two strips of ten tablets become 20 loose tablets. No product or lot IDs need to be copied.

Review the [hospital shift rehearsal](docs/hospital-shift.md), [cashier checks](docs/community.md#check-an-invoice-from-the-pharmacy) and [upgrade instructions](docs/upgrade.md) before a pilot. Use the standard CARE frontend. The server plugin enforces purchasing restrictions, reservations and handover checks. Integration status and troubleshooting stay in the operator tools.

Open an Odoo invoice or payment and choose **Open in CARE** to see the original document. **View billing account** opens the matching account. Staff can search by the CARE invoice number, payment reference or UUID. Patients, catalog entries and dispensing movements have links to their corresponding CARE records.

| Workflow | Source of truth | What crosses the connection |
| --- | --- | --- |
| Product Knowledge | CARE | One lot-tracked stock variant for each active definition, with its facility and dispensing unit |
| Purchase orders, receipts and supplier returns | Odoo | Batch, expiry and available loose units on each dispensing shelf |
| Warehouse operations, reservations and counts | Odoo | Available whole units per store and lot, including zero balances |
| Store-to-store deliveries | CARE | Reserve the exact Odoo lot at dispatch, complete the same move on receipt and credit the destination after confirmation |
| Dispenses and usable patient returns | CARE | Reserve the exact Odoo lot before accepting a dispense. Complete the same move at handover and track returns against the original issues |
| Service catalog | CARE | Service definitions, prices, categories, retirement and reactivation. Odoo uses service products for billing |
| Patient billing | CARE | Issued invoices, credit notes, completed patient payments, advances, refunds and cancellations. Odoo retains its own accounting references |
| Staff, optional | CARE | Department memberships, staff profiles and aggregated workload |

**Dispensing and dispatch require a live Odoo reservation.** If Odoo cannot assign all requested units, CARE refuses the issue or transfer. Preparing an order holds the units until handover or cancellation. Workers confirm movements and refresh balances after CARE commits. Keep the pharmacy online and follow the [stock cutover and recovery guide](docs/inventory-care.md).

## Components

| Add-on | Purpose |
| --- | --- |
| [care_theme](care_theme/README.rst) | CARE sign-in, home screen, app search, navigation and backend styling |
| [care_connector](care_connector/README.rst) | Company-scoped service authentication, service catalog, customer accounting and payment routes |
| [care_inventory](care_inventory/README.rst) | Automatic store and batch setup, product units, stock availability, transfers and dispensing history |
| [care_l10n_in](care_l10n_in) | Optional India localization using Odoo's Indian chart, GST, HSN/SAC, PAN and UPI |
| [account_discounts](account_discounts) | Optional discount group reporting |
| [cash_denomination](cash_denomination) and [cash_screens](cash_screens) | Optional cashier sessions and transfers in the company currency |

Start with [installation and configuration](docs/community.md). Existing deployments must read the [upgrade and reconciliation plan](docs/upgrade.md) before installing this release. Read the [audit](docs/audit.md) for findings, scope, residual risks and release checks.

## Packaging

Run the following commands from the repository root. The script validates manifest files, XML, CSV, Python syntax, dependencies, description pages and icons. It creates individual add-on archives and one six-module bundle in `dist/`. The wheel installs on the CARE server.

```sh
python scripts/package_addons.py
uv build --wheel --out-dir dist care_plugin
```

The optional HR, roster, lifecycle, training and payroll projects remain separate from the distribution. The local bootstrap can install staff and roster support. Review the payroll fork and local policies independently before using them. The six-module release has no payroll dependency.
