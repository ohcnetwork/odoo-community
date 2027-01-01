#!/bin/bash
# Sets up Odoo, with Care next to it, on a new Ubuntu server. cloud-init.yaml runs it; see docs/cloud.md. Safe to run again.
set -euo pipefail

DIR=/opt/odoo-community
ENV_FILE=/etc/odoo-community.env
BUILD_DIR=/opt/odoo_build
STATUS=/var/lib/odoo-status/install-status.txt
export HOME=/root DEBIAN_FRONTEND=noninteractive

mkdir -p "$(dirname "$STATUS")"
status() { echo "$(date -u +%FT%TZ) $*" | tee -a "$STATUS"; }
trap 'status "FAILED at line $LINENO"' ERR

# Until Caddy takes over port 80, show the progress there
python3 -m http.server 80 --directory "$(dirname "$STATUS")" > /dev/null 2>&1 &
progress=$!

status "Installing Docker"
apt-get -o DPkg::Lock::Timeout=600 update -q
apt-get -o DPkg::Lock::Timeout=600 install -yq docker.io docker-compose-v2 docker-buildx unattended-upgrades git curl

# Building and updating add-ons needs more memory than running them
if [ ! -f /swapfile ]; then
    fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile
    echo '/swapfile none swap sw 0 0' >> /etc/fstab
    swapon /swapfile
fi

# No SSH with passwords, only with keys
echo 'PasswordAuthentication no' > /etc/ssh/sshd_config.d/10-keys-only.conf
systemctl try-reload-or-restart ssh

if [ ! -f "$ENV_FILE" ]; then
    # A server named like an address, such as odoo.example.org, serves that address
    domain=${ODOO_DOMAIN:-$(curl -fsS -m 5 http://169.254.169.254/metadata/v1/hostname || hostname -f || hostname)}
    # DigitalOcean gives the public IP address here. With another provider, the server needs a name or ODOO_DOMAIN
    spare=
    if ip=$(curl -fsS -m 5 http://169.254.169.254/metadata/v1/interfaces/public/0/ipv4/address); then
        spare=odoo-${ip//./-}.sslip.io
    fi
    if [[ $domain != *.* ]]; then
        [ -n "$spare" ] || { status "FAILED: set ODOO_DOMAIN"; exit 1; }
        domain=$spare
        spare=
    fi
    care=
    if [ "${CARE:-true}" = true ]; then
        # odoo.example.org goes with care.example.org
        care=${CARE_DOMAIN:-${ip:+care-${ip//./-}.sslip.io}}
        care=${care:-care-$domain}
        [ -n "${CARE_DOMAIN:-}" ] || [[ $domain != odoo*.* ]] || care=care${domain#odoo}
        care_spare=${ip:+care-${ip//./-}.sslip.io}
        # Links from Odoo to Care use an address that works now. odoo-server domain changes it
        care_link=$care
        [ -z "$care_spare" ] || getent ahostsv4 "$care" | grep -q "^$ip " || care_link=$care_spare
    fi
    umask 077
    cat > "$ENV_FILE" <<EOF
ODOO_DOMAIN=$domain
ODOO_SPARE_DOMAIN=$spare
ODOO_IMAGE=${ODOO_IMAGE:-odoo-community:20.0}
ODOO_URL=https://$domain
ODOO_COMPANY=${ODOO_COMPANY:-}
ODOO_ADMIN_PASSWORD=$(openssl rand -hex 12)
CARE_ODOO_USERNAME=care-integration
CARE_ODOO_PASSWORD=$(openssl rand -hex 24)
ODOO_DB_PASSWORD=$(openssl rand -hex 24)
ODOO_COUNTRY=${ODOO_COUNTRY:-IN}
ODOO_BILLING=${ODOO_BILLING:-true}
ODOO_WHOLE_UNIT_ROUNDING=${ODOO_WHOLE_UNIT_ROUNDING:-true}
ODOO_HR=${ODOO_HR:-true}
ODOO_ZERO_GST=${ODOO_ZERO_GST-exempt}
EOF
    [ -z "$care" ] || cat >> "$ENV_FILE" <<EOF
CARE_DOMAIN=$care
CARE_SPARE_DOMAIN=$care_spare
CARE_BASE_URL=https://$care_link
CARE_IMAGE=${CARE_IMAGE:-ghcr.io/ohcnetwork/care:latest}
CARE_WEB_VERSION=${CARE_WEB_VERSION:-develop}
CARE_SAMPLE_DATA=${CARE_SAMPLE_DATA:-true}
CARE_ODOO_BILLING_SYNC=true
CARE_ODOO_CATALOG_SYNC=true
CARE_ODOO_INVENTORY_SYNC=${CARE_ODOO_INVENTORY_SYNC:-false}
CARE_ADMIN_PASSWORD=$(openssl rand -hex 12)
CARE_STAFF_PASSWORD=$(openssl rand -hex 12)
CARE_DB_PASSWORD=$(openssl rand -hex 24)
CARE_FILES_PASSWORD=$(openssl rand -hex 24)
CARE_SECRET_KEY=$(openssl rand -hex 32)
EOF
    umask 022
fi

if grep -q '^CARE_DOMAIN=' "$ENV_FILE" && ! grep -q '^CARE_JWKS=' "$ENV_FILE"; then
    status "Downloading Care"
    # The key Care signs with. Made once, so files and links stay valid after a restart
    jwks=$(docker run --rm "$(sed -n 's/^CARE_IMAGE=//p' "$ENV_FILE")" \
        python -c "from care.utils.jwks.generate_jwk import generate_encoded_jwks as make; print(make())")
    echo "CARE_JWKS=$jwks" >> "$ENV_FILE"
fi

ln -sf "$DIR/cloud/odoo-server" /usr/local/bin/odoo-server
cat > /etc/cron.d/odoo-backup <<'EOF'
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
# 1:30 AM in India
0 20 * * * root odoo-server backup 2>&1 | logger -t odoo-backup
EOF

if grep -q '^ODOO_IMAGE=odoo-community:' "$ENV_FILE" && [ ! -d "$BUILD_DIR" ]; then
    git clone --depth 1 --branch "${ODOO_BUILD_BRANCH:-btk/project-thread-mshpuj}" https://github.com/bodhish/odoo_build "$BUILD_DIR"
fi

status "Building Odoo"
odoo-server base_image
status "Building the add-ons"
odoo-server compose build -q
kill "$progress" 2> /dev/null || true
wait "$progress" 2> /dev/null || true
odoo-server compose up -d --no-deps caddy
status "Installing the add-ons"
odoo-server compose up -d odoo

status "Waiting for Odoo"
for _ in $(seq 60); do
    odoo-server compose exec -T odoo curl -fs -o /dev/null http://localhost:8069/web/login && break
    sleep 5
done

# Sign in as both users, so a broken setup shows here and not later. Only the setup container knows the passwords
odoo-server compose run --rm --no-deps -T odoo-setup python3 - <<'EOF' | while read -r line; do status "$line"; done
import os, xmlrpc.client
server = xmlrpc.client.ServerProxy("http://odoo:8069/xmlrpc/2/common")
for label, login, key in [("Admin", "admin", "ODOO_ADMIN_PASSWORD"), ("Care", os.environ["CARE_ODOO_USERNAME"], "CARE_ODOO_PASSWORD")]:
    uid = server.authenticate(os.environ["ODOO_DB"], login, os.environ[key], {})
    print(f"{label} sign-in {'works' if uid else 'FAILED'}")
EOF

if grep -q '^CARE_DOMAIN=' "$ENV_FILE"; then
    status "Installing Care"
    odoo-server compose up -d
    for _ in $(seq 60); do
        odoo-server compose exec -T care curl -fs -o /dev/null http://localhost:9000/ping/ && break
        sleep 5
    done
    status "Sending Care's records to Odoo"
    # Care works without this, so a problem here doesn't stop the install. The log has the details
    if odoo-server connect; then status "Care and Odoo are connected"; else status "WARNING: odoo-server connect found a problem"; fi
fi

odoo-server backup > /dev/null
status "First backup made"
status "DONE $(git -C "$DIR" rev-parse --short HEAD)"
systemd-run --on-active=6h rm -f "$STATUS"
