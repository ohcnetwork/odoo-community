# Care's published server image with the Odoo plugin, and Caddy with Care's published web app
ARG CARE_IMAGE=ghcr.io/ohcnetwork/care:latest
FROM ${CARE_IMAGE} AS care
USER root
COPY care_plugin /opt/plugins/care_odoo_community
# Care's sample data needs faker, which the published image leaves out
RUN /app/.venv/bin/pip install --no-cache-dir /opt/plugins/care_odoo_community faker==38.2.0
COPY cloud/care/sample_settings.py /app/config/settings/cloud_sample.py
COPY cloud/care/setup.sh cloud/care/sample_data.py /opt/cloud/
USER django
ENV ADDITIONAL_PLUGS='[{"name": "care_odoo_community", "package_name": "care_odoo_community", "version": ""}]'

FROM ${CARE_IMAGE} AS web-files
USER root
ARG CARE_WEB_VERSION=develop
# Changes with every build of the web app, so Docker downloads it again. odoo-server sets it
ARG CARE_WEB_DIGEST=
COPY cloud/care/download_web.py /opt/
RUN python3 /opt/download_web.py "$CARE_WEB_VERSION" /srv/care

FROM caddy:2 AS web
COPY --from=web-files /srv/care /srv/care
COPY cloud/care/runtime-env.js /srv/care/runtime-env.js
