#!/bin/bash
# Sets up Odoo on a new Ubuntu server. cloud-init.yaml runs it; see docs/cloud.md. Safe to run again.
set -euo pipefail

DIR=/opt/odoo-community
ENV_FILE=/etc/odoo-community.env
STATUS=/var/lib/odoo-status/install-status.txt
export HOME=/root DEBIAN_FRONTEND=noninteractive

mkdir -p "$(dirname "$STATUS")"
status() { echo "$(date -u +%FT%TZ) $*" | tee -a "$STATUS"; }
trap 'status "FAILED at line $LINENO"' ERR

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
systemctl reload ssh

if [ ! -f "$ENV_FILE" ]; then
    ip=$(curl -fsS http://169.254.169.254/metadata/v1/interfaces/public/0/ipv4/address)
    domain=${ODOO_DOMAIN:-odoo-${ip//./-}.sslip.io}
    umask 077
    cat > "$ENV_FILE" <<EOF
ODOO_DOMAIN=$domain
ODOO_URL=https://$domain
ODOO_COMPANY=${ODOO_COMPANY:-}
ODOO_ADMIN_PASSWORD=$(openssl rand -hex 12)
CARE_ODOO_USERNAME=care-integration
CARE_ODOO_PASSWORD=$(openssl rand -hex 24)
ODOO_DB_PASSWORD=$(openssl rand -hex 24)
EOF
    umask 022
fi

ln -sf "$DIR/cloud/odoo-server" /usr/local/bin/odoo-server
cat > /etc/cron.d/odoo-backup <<'EOF'
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
# 1:30 AM in India
0 20 * * * root odoo-server backup 2>&1 | logger -t odoo-backup
EOF

status "Building Odoo"
odoo-server compose build -q
odoo-server compose up -d --no-deps caddy
status "Installing the add-ons"
odoo-server compose up -d

status "Waiting for Odoo"
for _ in $(seq 60); do
    odoo-server compose exec -T odoo curl -fs -o /dev/null http://localhost:8069/web/login && break
    sleep 5
done

# Sign in as both users, so a broken setup shows here and not later
odoo-server compose exec -T -e ODOO_DB=odoo odoo python3 - <<'EOF' | while read -r line; do status "$line"; done
import os, xmlrpc.client
server = xmlrpc.client.ServerProxy("http://localhost:8069/xmlrpc/2/common")
for label, login, key in [("Admin", "admin", "ODOO_ADMIN_PASSWORD"), ("Care", os.environ["CARE_ODOO_USERNAME"], "CARE_ODOO_PASSWORD")]:
    uid = server.authenticate(os.environ["ODOO_DB"], login, os.environ[key], {})
    print(f"{label} sign-in {'works' if uid else 'FAILED'}")
EOF

odoo-server backup > /dev/null
status "First backup made"
status "DONE $(git -C "$DIR" rev-parse --short HEAD)"
systemd-run --on-active=6h rm -f "$STATUS"
