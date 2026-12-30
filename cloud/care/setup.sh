#!/bin/bash
# Prepares Care's database, and loads the sample hospital into an empty one. Runs before Care starts, every time
set -euo pipefail
cd /app
./wait_for_db.sh
python manage.py migrate --noinput
python manage.py sync_permissions_roles
python manage.py sync_valueset
if [ "${CARE_SAMPLE_DATA:-false}" = true ]; then
    # The passwords change in the same step, because the ones in the sample data are public
    DJANGO_SETTINGS_MODULE=config.settings.cloud_sample python manage.py shell --verbosity 0 < /opt/cloud/sample_data.py
fi
