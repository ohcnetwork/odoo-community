# Odoo Community 20 and CARE integration modules
FROM odoo:20

USER root
COPY requirements.txt /tmp/requirements.txt
RUN pip3 install --no-cache-dir --break-system-packages --ignore-installed -r /tmp/requirements.txt

# Not /mnt/extra-addons: the base image makes that a volume, and Docker would keep the old add-ons there on updates
COPY --chown=odoo:odoo . /mnt/care-addons
COPY --chown=odoo:odoo docker/odoo.conf /etc/odoo/odoo.conf
USER odoo
