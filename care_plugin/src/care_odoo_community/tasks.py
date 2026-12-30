import logging
from datetime import timedelta

from celery import current_app, shared_task
from celery.schedules import crontab
from django.utils import timezone

from care_odoo_community.connector.connector import OdooConnectionError
from care_odoo_community.inventory.tasks import sync_odoo_inventory  # noqa: F401
from care_odoo_community.settings import plugin_settings

logger = logging.getLogger(__name__)


@shared_task(
    name="care_odoo_community.tasks.sync_employee",
    autoretry_for=(OdooConnectionError,),
    max_retries=5,
    retry_backoff=60,
)
def sync_employee(user_external_id: str, name: str) -> int | None:
    """Send a user's staff record to Odoo, as it is in Care when this runs. The name is for users deleted for good."""
    # Import here to avoid circular imports
    from care.users.models import User

    from care_odoo_community.resources.employee.resource import OdooEmployeeResource

    if not plugin_settings.CARE_ODOO_HR_SYNC:
        return None
    user = User.objects.get_entire_queryset().filter(external_id=user_external_id).first()
    if user is None:
        return OdooEmployeeResource().retire_employee_in_odoo_api(user_external_id, name)
    return OdooEmployeeResource().sync_employee_to_odoo_api(user)


@shared_task(
    name="care_odoo_community.tasks.sync_workload",
    autoretry_for=(OdooConnectionError,),
    max_retries=3,
    default_retry_delay=900,
)
def sync_workload(days: int = 2) -> dict:
    """Send patients per department for the last days. Two by default, as records are often completed a day late."""
    from care_odoo_community.resources.employee.workload import sync_workload_to_odoo_api

    if not plugin_settings.CARE_ODOO_HR_SYNC:
        return {}
    yesterday = timezone.localdate() - timedelta(days=1)
    result = sync_workload_to_odoo_api(yesterday - timedelta(days=days - 1), yesterday)
    logger.info("Patients per department sent to Odoo: %s", result)
    return result


@current_app.on_after_finalize.connect
def setup_periodic_tasks(sender, **kwargs):
    if plugin_settings.CARE_ODOO_HR_SYNC:
        sender.add_periodic_task(
            crontab(hour="1", minute="30"),
            sync_workload.s(),
            name="care_odoo_community_sync_workload",
        )
    if plugin_settings.CARE_ODOO_BILLING_SYNC:
        sender.add_periodic_task(60, send_billing.s(), name="care_odoo_community_send_billing")


@shared_task
def send_billing(account_id=None):
    from care_odoo_community.billing import flush_billing

    if plugin_settings.CARE_ODOO_BILLING_SYNC:
        return flush_billing(account_id)
