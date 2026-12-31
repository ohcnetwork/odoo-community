# Running Odoo and CARE on a cloud server

`cloud/` adds what [the basic setup](community.md) leaves out: HTTPS, worker processes, a backup every night, and CARE
itself next to Odoo. It is sized for one Ubuntu 24.04 server with 2 CPUs and 4 GB of memory, enough for trying both out
with a few people. For a hospital's daily work, take a larger server and test it under load first.

## Create the server

1. Create an Ubuntu 24.04 server with your SSH key, and paste [cloud/cloud-init.yaml](../cloud/cloud-init.yaml) as its
   user data. Put the hospital's name in `ODOO_COMPANY`. To use your own address, name the server after it, such as
   `odoo.example.org`, or set `ODOO_DOMAIN` on that line. The `sslip.io` addresses below work as well, on
   DigitalOcean only.
2. Let only ports 22, 80 and 443 in with the provider's firewall.
3. Point the DNS records of `odoo.example.org` and `care.example.org` at the server, now or later. An address gets its
   certificate at the first visit.
4. Wait about 15 minutes. Odoo is also at `https://odoo-<IP address with dashes>.sslip.io` and CARE at
   `https://care-<IP address with dashes>.sslip.io`. `/install-status.txt` on Odoo's address shows the progress for the
   first 6 hours, and the full log is `/var/log/odoo-install.log`.

These can be set on the same line in `cloud-init.yaml`:

| Setting | Default | Purpose |
| --- | --- | --- |
| `CARE` | `true` | `false` installs only Odoo |
| `CARE_DOMAIN` | `care` in place of `odoo` in Odoo's address | CARE's address |
| `CARE_SAMPLE_DATA` | `true` | Loads a fictional hospital in Kerala with staff, 144 patients and bills. **Use `false` for a real hospital** |
| `ODOO_ZERO_GST` | `exempt` | What a 0% GST line from CARE means: `exempt`, `nil_rated`, `non_gst`, or empty. Ask the accountant |
| `CARE_ODOO_INVENTORY_SYNC` | `false` | Lets Odoo own the pharmacy stock. For a CARE that already holds stock, run `odoo-server stock` instead |

Passwords are made on the server and are only in `/etc/odoo-community.env`. Read them with
`ssh root@<server> cat /etc/odoo-community.env`.

- Odoo: sign in as `admin` with `ODOO_ADMIN_PASSWORD`.
- CARE: sign in as `admin` with `CARE_ADMIN_PASSWORD`. The sample staff, such as `care-doctor` and `care-nurse`, all have
  `CARE_STAFF_PASSWORD`, not the public password from CARE's documentation.

They count only when the accounts are made. Change a password later in Odoo or CARE, or with `odoo-server user`.

### Where Odoo and CARE come from

`install.sh` builds Odoo from source with [odoo_build](https://github.com/bodhish/odoo_build), cloned to
`/opt/odoo_build`, and puts the add-ons on top. `ODOO_BUILD_BRANCH` chooses its branch. To use Docker's official image
instead, set `ODOO_IMAGE=odoo:20` on the line in `cloud-init.yaml`. `odoo-server update` builds Odoo again when that
branch names a newer one.

CARE is what the project publishes from its `develop` branch, with [the Odoo plugin](../care_plugin/README.md) added.
`CARE_IMAGE` and `CARE_WEB_VERSION` in `/etc/odoo-community.env` choose another version of the server and the web app.

## Look after it

| Command on the server | What it does |
| --- | --- |
| `odoo-server update` | Backs up, then installs the newest version of `main` |
| `odoo-server domain odoo.example.org care.example.org` | Moves Odoo and CARE to other addresses. Point their DNS records at the server first |
| `odoo-server user <username>` | Adds an administrator to Odoo and CARE, or gives somebody a new password in both. Asks for the password |
| `odoo-server connect` | Sends CARE's services, staff, bills and payments that are not in Odoo yet, and checks the connection |
| `odoo-server stock` | Backs up, moves the stock CARE holds to Odoo, and keeps both in sync from then on. Read [Pharmacy stock](#pharmacy-stock) first |
| `odoo-server backup` | Makes a backup now |
| `odoo-server restore <file>` | Replaces everything in Odoo and CARE with a backup. The data from before is kept until the next restore |
| `odoo-server compose logs --tail 100 odoo` | Shows Odoo's log |

Backups are made at 1:30 AM India time, include the uploaded files, and are kept for 14 days in `/var/backups/odoo`.
**They are on the same server, so they don't help if the server is lost.** Also turn on the provider's backups, or copy
that folder to another place.

On a larger server, set `ODOO_WORKERS` in `/etc/odoo-community.env` (about 2 per CPU, and 1 GB of memory for each), then
run `odoo-server start`.

## How CARE and Odoo work together

New services, staff, bills and payments in CARE go to Odoo within a minute. Drafts of bills stay in CARE. Patients can't
sign in to CARE, because that needs an SMS service.

To use this Odoo from a CARE on another server, install with `CARE=false` and give that CARE these settings, with
`CARE_ODOO_PASSWORD` from the file above. The rest is in [community.md](community.md).

```bash
CARE_ODOO_HOST=odoo.example.org
CARE_ODOO_PORT=443
CARE_ODOO_PROTOCOL=https
CARE_ODOO_DATABASE=odoo
CARE_ODOO_USERNAME=care-integration
```

### Pharmacy stock

The stock stays in CARE until you run `odoo-server stock`. It closes CARE for a few minutes and moves every balance, lot
number and expiry date to Odoo. Finish open work first, because it also:

- closes store requests and deliveries that are not finished. Units on their way go back to the store that sent them;
- cancels medicines that are being prepared, with their charges, and returns the units. They can be dispensed again;
- gives lots with a missing or repeated number a new one. Expired lots, and lots without an expiry date, can't be
  dispensed until their date is corrected in Odoo.

After that, buy, receive and count stock in Odoo. CARE shows it within a minute. Dispensing and transfers stay in CARE
and reach Odoo at once, so Odoo has to be running. Medicines handed over before the move can't be returned in CARE.
More is in [inventory-care.md](inventory-care.md).

## Email

Many providers, DigitalOcean among them, block the usual mail ports on new servers. Use a mail service that accepts
port 2525.
