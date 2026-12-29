# Running Care on Odoo 20 Community

These add-ons run on Odoo 20 Community, without an Enterprise subscription. What came from Enterprise is replaced by
the add-ons below. `payroll` and `payroll_account` are the [OCA payroll](https://github.com/OCA/payroll) add-ons
(LGPL-3), ported here because OCA has no Odoo 20 version yet.

## Start an instance

```bash
export CARE_ODOO_PASSWORD=...     # what Care signs in with
export ODOO_ADMIN_PASSWORD=...    # the Odoo admin
docker compose up -d --build
```

`odoo-setup` creates the database for an Indian company, installs every add-on, sets the passwords, adds the journals
and payment methods Care pays into (cash, bank, card, debit card, UPI and Care of Account), and stops. Odoo then
starts on port 8069. The same command updates an existing instance. Data is kept in the volumes `odoo-db` and
`odoo-data`; `docker compose down -v` deletes them.

Optional: `ODOO_URL` (the address staff open, such as `https://odoo.example.org`; links in emails use it),
`ODOO_COMPANY` (the hospital's name, shown on screens and printed bills),
`ODOO_PORT`, `ODOO_DB` (default `odoo`), `CARE_ODOO_USERNAME` (default `care-integration`), `ODOO_DB_PASSWORD`, and
`ODOO_MODULES`, a comma-separated list that replaces the full one. For a server on the internet, with HTTPS and backups,
see [cloud.md](cloud.md).

Then add the [care_odoo_community](../care_plugin) plugin to Care. Its README has the entry for `plug_config.py` and every
setting. It needs these from here:

```bash
CARE_ODOO_HOST=localhost
CARE_ODOO_PORT=8069
CARE_ODOO_PROTOCOL=http
CARE_ODOO_DATABASE=odoo
CARE_ODOO_USERNAME=care-integration
CARE_ODOO_PASSWORD=...
```

Cashiers need the [cash screens](../cash_screens) as well, to open a session before they take cash.

Send what Care already has:

```bash
python manage.py sync_to_odoo all
```

The Celery worker is only needed for later changes: this command sends everything itself, at about one record a second.
Payments sync only when they name a billing counter (location), and cash only while that cashier has an open cash session.
So load Care's own test fixtures before you switch the plugin on.

Don't reuse a Care username for the Odoo admin or integration user: Care finds Odoo users by username.

## Add-ons

This repository holds what a hospital needs for the finance and staff objective elements (OEs) of the NABH HIS
standards, on the Advanced level.

| Area | Add-on | What it does | NABH OEs |
| --- | --- | --- | --- |
| Care connection | `care_connector` | Receives patients, suppliers, products, invoices and payments from Care | All below |
| Invoices | `account_discounts` | Keeps Care's discounts on invoices | FPM.3.d |
| Payments | `cash_denomination` | Cash sessions and handovers, which Care's cash payments need | FPM.3.e |
| Goods received | `grn_number_in_vendor_bill` | Goods receipt number on supplier bills | FPM.1.e, FPM.2.a |
| Insurance | `care_insurance` | Claims on invoices, with approval, rejection and settlement | FPM.4.d, FPM.4.h |
| Supplier bills | `care_vendor_payments` | Bill rules, approval, scheduled payments, supplier notices, dues by age | FPM.2.a to FPM.2.g |
| Staff | `care_hr` | Employees and departments from Care, staff file with expiry reminders | HRM.1.a, HRM.1.b |
| Duty roster | `care_hr_roster` | Duty rules, rosters, swaps, staffing needs and forecast, attendance | HRM.1.c to HRM.1.g |
| Appraisal and training | `care_hr_development` | Appraisal ratings, training calendar, attendance and feedback | HRM.1.h, HRM.3.b, HRM.3.c |
| Payroll | `care_payroll` | Indian payroll and payslips, on OCA `payroll` and `payroll_account` | HRM.1.i |
| Hiring to exit | `care_hr_lifecycle` | Requisitions, recruitment, induction and exit checklists | HRM.2.a, HRM.2.b, HRM.3.a |
| Look | `care_theme` | Care's colours and font, a home screen with app icons, and Care's sign-in page | |

`care_theme` only changes the look, so it can be uninstalled at any time. It hides the passkey button on the sign-in page.
The home screen's groups and icons are in `care_theme/static/src/home/apps.js`; an app that is not listed there appears
under More.

Setup turns off Odoo's "Don't have an account?" sign-up, because Care or the admin adds every user.

Don't install these next to the Enterprise add-ons they replace: Payroll, Planning and Appraisals.

## Set up after installing

1. **Vendor bills**: choose a GRN sequence on each bill before posting, or map store locations to sequences with
   `CARE_ODOO_GRN_SEQUENCE_MAP` in Care. The bill rules only warn at first, except for duplicates. Set them to block when
   you are ready.
2. **Payroll**: Settings > Payroll holds the PF, ESI, professional tax and TDS settings. The defaults follow the rules
   known in December 2026, such as the PF wage ceiling of ₹25,000. **Have your accountant confirm every rate before the
   first payroll.** Extra hours are paid once the attendance is approved.
3. **Supplier payments**: Settings > Invoicing > Supplier Payments chooses how suppliers are paid. Paying by hand, or with a
   file for the bank, needs no account. RazorpayX needs its keys, the account number and a webhook to
   `https://<odoo>/api/care/payout/razorpayx/<company id>`. The `test` gateway pays nobody and is meant for trials.
   Try RazorpayX in its test mode first: the add-on is tested against simulated answers only.
4. **Insurance claims**: in Settings > Invoicing, set the insurance tag to the ID of the Care account tag for insured
   patients, and set the same ID as `CARE_INSURANCE_TAG_ID` in Care. Invoices of tagged accounts can then be claimed. Add
   each insurer with a receivable account. A claim covers only invoices with no payment yet.
5. **Roster**: add shift types, duty rules and staffing needs, then generate a roster.
6. **Email and SMS**: payslips, rosters and notices need an outgoing mail server. SMS uses Odoo's own SMS service.
7. **Staff access**: open an employee and choose *Give Odoo Access* for staff who should see their own shifts, leave,
   payslips and appraisal in Odoo. Community has no fee per user.

## Tests

```bash
docker compose run --rm --no-deps -v "$PWD:/mnt/care-addons:ro" odoo-setup \
  odoo -d test -i care_vendor_payments --test-tags /care_vendor_payments --stop-after-init
```
