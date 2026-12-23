# Odoo 20 Community with the Care add-ons and the open source payroll they build on
FROM odoo:20

USER root
COPY requirements.txt /tmp/requirements.txt
RUN pip3 install --no-cache-dir --break-system-packages --ignore-installed -r /tmp/requirements.txt

# Not /mnt/extra-addons: the base image makes that a volume, and Docker would keep the old add-ons there on updates
COPY --chown=odoo:odoo . /mnt/care-addons
COPY docker/odoo.conf /etc/odoo/odoo.conf
USER odoo
