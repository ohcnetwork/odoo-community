# CARE for Odoo Community 20

Use Odoo for procurement, receipts, warehouse operations and accounting. Use [CARE](https://github.com/ohcnetwork/care) for clinical care and dispensing. The companion [CARE plugin](care_plugin) connects the two servers. Each feature starts disabled in CARE.

| Workflow | Source of truth | What crosses the connection |
| --- | --- | --- |
| Purchase orders, vendor bills, receipts and supplier returns | Odoo | Only the effect on available stock |
| Transfers, reservations and stock counts | Odoo | Available whole units per mapped store, variant and lot, including zero balances |
| Dispenses and usable patient returns | CARE | One stock movement per issue, return allocation or reversal, keyed by a stable event ID |
| Patient billing, optional | CARE | Issued invoices, payments, refunds and cancellations. Odoo retains its own accounting references |
| Staff, optional | CARE | Department memberships, staff profiles and aggregated workload |

**Inventory sync is asynchronous.** Use dedicated dispensing shelves. Odoo can reject an issue if another process consumes the last available units before the movement arrives. CARE stops new dispensing against failed movements and stale snapshots. Follow the [stock cutover and recovery guide](docs/inventory-care.md).

## Components

| Add-on | Purpose |
| --- | --- |
| [care_connector](care_connector/README.rst) | Company-scoped service authentication, service catalog, customer accounting and payment routes |
| [care_inventory](care_inventory/README.rst) | Dispensing locations, product and lot mappings, stock availability and movement history |
| [care_l10n_in](care_l10n_in) | Optional India localization using Odoo's Indian chart, GST, HSN/SAC, PAN and UPI |
| [account_discounts](account_discounts) | Optional discount group reporting |
| [cash_denomination](cash_denomination) and [cash_screens](cash_screens) | Optional cashier sessions and transfers in the company currency |

Start with [installation and configuration](docs/community.md). Existing deployments must read the [upgrade and reconciliation plan](docs/upgrade.md) before installing this release. Read the [audit](docs/audit.md) for findings, scope, residual risks and release checks.

## Packaging

Run the following commands from the repository root. The script validates manifest files, XML, CSV, Python syntax, dependencies, description pages and icons. It creates individual add-on archives and one five-module bundle in `dist/`. The wheel installs on the CARE server.

```sh
python scripts/package_addons.py
uv build --wheel --out-dir dist care_plugin
```

The optional HR, roster, lifecycle, training and payroll projects remain separate from the distribution. The local bootstrap can install staff and roster support. Review the payroll fork and local policies independently before using them. The five-module release has no payroll dependency.
