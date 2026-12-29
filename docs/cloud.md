# Running Odoo on a cloud server

`cloud/` adds what [the basic setup](community.md) leaves out: HTTPS, worker processes, and a backup every night. It is
sized for one Ubuntu 24.04 server with 2 CPUs and 4 GB of memory, enough for about 12 people at once (an estimate, not
load tested).

## Create the server

1. Create an Ubuntu 24.04 server with your SSH key, and paste [cloud/cloud-init.yaml](../cloud/cloud-init.yaml) as its
   user data. Put the hospital's name in `ODOO_COMPANY`. To use your own address, name the server after it,
   such as `odoo.example.org`, or set `ODOO_DOMAIN` on that line, and point the address at the server. The `sslip.io` address below works as well, on DigitalOcean only.
2. Let only ports 22, 80 and 443 in with the provider's firewall.
3. Wait about 10 minutes. Odoo is at `https://odoo-<IP address with dashes>.sslip.io`.
   `/install-status.txt` there shows the progress for the first 6 hours, and the full log is `/var/log/odoo-install.log`.

Passwords are made on the server and are only in `/etc/odoo-community.env`. Read them with
`ssh root@<server> cat /etc/odoo-community.env`. Sign in to Odoo as `admin`.

Every update sets the `admin` and Care passwords to the ones in that file. To change one, edit the file and run
`odoo-server start`.

### Where Odoo comes from

`install.sh` builds Odoo from source with [odoo_build](https://github.com/bodhish/odoo_build), cloned to
`/opt/odoo_build`, and puts the add-ons on top. `ODOO_BUILD_BRANCH` chooses its branch. To use Docker's official image
instead, set `ODOO_IMAGE=odoo:20` on the line in `cloud-init.yaml`. `odoo-server update` builds Odoo again when that
branch names a newer one.

## Look after it

| Command on the server | What it does |
| --- | --- |
| `odoo-server update` | Backs up, then installs the newest version of `main` |
| `odoo-server domain odoo.example.org` | Moves Odoo to your own address. Point its DNS record at the server first |
| `odoo-server user <username>` | Adds an administrator, or gives somebody a new password. Asks for the password |
| `odoo-server backup` | Makes a backup now |
| `odoo-server restore <file>` | Replaces everything in Odoo with a backup. The data from before is kept until the next restore |
| `odoo-server compose logs --tail 100 odoo` | Shows Odoo's log |

Backups are made at 1:30 AM India time, include the uploaded files, and are kept for 14 days in `/var/backups/odoo`.
**They are on the same server, so they don't help if the server is lost.** Also turn on the provider's backups, or copy
that folder to another place.

On a larger server, set `ODOO_WORKERS` in `/etc/odoo-community.env` (about 2 per CPU, and 1 GB of memory for each), then
run `odoo-server start`.

## Connect Care

Use these in Care, with `CARE_ODOO_PASSWORD` from the file above. The rest is in [community.md](community.md).

```bash
CARE_ODOO_HOST=odoo.example.org
CARE_ODOO_PORT=443
CARE_ODOO_PROTOCOL=https
CARE_ODOO_DATABASE=odoo
CARE_ODOO_USERNAME=care-integration
```

## Email

Many providers, DigitalOcean among them, block the usual mail ports on new servers. Use a mail service that accepts
port 2525.
