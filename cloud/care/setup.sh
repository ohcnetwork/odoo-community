#!/bin/bash
# Prepares Care's database, and loads the sample hospital into an empty one. Runs before Care starts, every time
set -euo pipefail
cd /app
./wait_for_db.sh
python manage.py migrate --noinput
# care-beat does this as well. Stopped halfway, it leaves a lock behind that blocks everyone for 15 minutes.
# It is not running now, so the lock can go
python manage.py shell --verbosity 0 <<'EOF'
from django.core.cache import cache
from django.core.management import call_command
cache.delete("lock:sync_permissions_roles")
call_command("sync_permissions_roles")
call_command("sync_valueset")
EOF
if [ "${CARE_SAMPLE_DATA:-false}" = true ]; then
    # The passwords change in the same step, because the ones in the sample data are public
    DJANGO_SETTINGS_MODULE=config.settings.cloud_sample python manage.py shell --verbosity 0 < /opt/cloud/sample_data.py
fi
