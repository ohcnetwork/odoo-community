# care_odoo_community

The [Care](https://github.com/ohcnetwork/care) plugin that connects Care with the Odoo Community add-ons in this
repository. To set up Odoo itself, see [docs/community.md](../docs/community.md).

It is a plugin of its own: [care_odoo_be](https://github.com/ohcnetwork/care_odoo_be) (`care_odoo`) is for Odoo
Enterprise. Install one or the other. Care refuses to start with both, as each would send every bill and payment.

## What it sends to Odoo

| From Care | In Odoo | NABH OEs |
| --- | --- | --- |
| Suppliers, and completed purchase deliveries with the quantity ordered | Suppliers and draft vendor bills with a goods receipt number | FPM.1.e, FPM.2 |
| Services, products and their categories | Products with GST | FPM.3.d |
| Issued and cancelled invoices, with discounts and the insurance tag | Customer invoices and credit notes | FPM.3.d, FPM.4.d |
| Payments, cash sessions and handovers | Payments and cash sessions | FPM.3.e |
| Staff, their departments and roles | Employees and departments | HRM.1.a, HRM.1.b |
| Patients per department, every night | Workload for the staffing forecast | HRM.1.f |

Staff read their own record back through Care, and nobody else's:

| Endpoint | Returns |
| --- | --- |
| `GET /api/care_odoo_community/employee/me/` | Department, shifts, training, induction steps, forms, appraisal and payslips |
| `GET /api/care_odoo_community/employee/me/payslip/<id>/` | One of their payslips as a PDF |

## Install

Add it to Care's `plug_config.py`, or as JSON to `ADDITIONAL_PLUGS`:

```python
Plug(
    name="care_odoo_community",
    package_name="git+https://github.com/ohcnetwork/odoo-community.git",
    version="@main#subdirectory=care_plugin",
    configs={
        "CARE_ODOO_HOST": "localhost",
        "CARE_ODOO_PORT": "8069",
        "CARE_ODOO_PROTOCOL": "http",
        "CARE_ODOO_DATABASE": "odoo",
        "CARE_ODOO_USERNAME": "care-integration",
        "CARE_ODOO_PASSWORD": "...",
    },
)
```

Then send what Care already has. This includes staff, for whom no induction is started:

```bash
python manage.py sync_to_odoo all
python manage.py sync_to_odoo workload --days 60   # optional: more history for the staffing forecast
```

Later changes are sent as they happen. Staff and patient counts need the Celery worker and beat.

## Settings

Each one is read from `configs`, then from the environment.

| Setting | Meaning |
| --- | --- |
| `CARE_ODOO_HOST`, `CARE_ODOO_DATABASE`, `CARE_ODOO_USERNAME`, `CARE_ODOO_PASSWORD` | Where Odoo is and how to sign in. Required |
| `CARE_ODOO_PROTOCOL` | `http` or `https`. `https` by default |
| `CARE_ODOO_PORT` | Left out of the address when empty |
| `CARE_ODOO_HR_SYNC` | Staff and patient counts. On by default. Set to `false` when Odoo is used for finance only |
| `CARE_ODOO_GRN_SEQUENCE_MAP` | Which goods receipt sequence a store uses: `<location id>=grn.number.sequence,...`, or a dict in `configs`. Child locations need their own entry. Other stores get their number when the bill is posted |
| `CARE_ODOO_INTERNAL_SUPPLIER_ID` | Suppliers, by ID, whose deliveries are not billed |
| `CARE_INSURANCE_TAG_ID` | The account tag that marks an insured patient's invoices |
| `CARE_PATIENT_OFFICIAL_IDENTIFIER` | The patient identifier shown on invoices |
| `CARE_ODOO_CLEANUP_DELAY_SECONDS` | How long to wait before checking that Care kept what it sent. 30 by default |

## Vendor bills

Completing a purchase delivery creates a draft vendor bill. While it is a draft, reopening and completing the delivery
updates the same bill, and abandoning the delivery cancels it. Once the bill is posted, Care refuses both: reset the bill
to draft in Odoo first.

## Cash sessions

A cash payment needs an open cash session. The [cash screens](https://github.com/ohcnetwork/care_cash_management_fe) for
Care call `/api/care_odoo/`, the address of the Enterprise plugin, unless they are built with
`REACT_ODOO_PLUGIN=care_odoo_community`. For a version without that option, let your proxy rewrite `/api/care_odoo/` to
`/api/care_odoo_community/`.

## Tests

From a Care checkout with this plugin installed and configured:

```bash
python manage.py test care_odoo_community
```
