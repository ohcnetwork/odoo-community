import os

from django.core.management import call_command
from django.db import transaction

from care.facility.models import Facility
from care.users.models import User

if Facility.objects.exists():
    print("This Care has a hospital, so no sample data was loaded")
else:
    with transaction.atomic():
        call_command("load_fixtures")
        for user in User.objects.all():
            if user.has_usable_password():
                user.set_password(os.environ["CARE_ADMIN_PASSWORD" if user.is_superuser else "CARE_STAFF_PASSWORD"])
                user.save(update_fields=["password"])
    print("Sample data loaded")
