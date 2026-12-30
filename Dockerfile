# Odoo Community 20 and CARE integration modules
# ODOO_IMAGE can be another image laid out the same, such as one built with github.com/bodhish/odoo_build
ARG ODOO_IMAGE=odoo:20
FROM ${ODOO_IMAGE}

USER root
COPY requirements.txt /tmp/requirements.txt
RUN pip3 install --no-cache-dir --break-system-packages --ignore-installed -r /tmp/requirements.txt

# Not /mnt/extra-addons: the base image makes that a volume, and Docker would keep the old add-ons there on updates
COPY --chown=odoo:odoo . /mnt/care-addons
COPY --chown=odoo:odoo docker/odoo.conf /etc/odoo/odoo.conf
USER odoo
