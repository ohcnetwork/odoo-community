import logging
from functools import partial

from care.emr.models.invoice import Invoice
from care.emr.models.organization import FacilityOrganizationUser
from care.emr.models.payment_reconciliation import PaymentReconciliation
from care.emr.resources.invoice.spec import (
    INVOICE_CANCELLED_STATUS,
    InvoiceStatusOptions,
)
from care.emr.resources.payment_reconciliation.spec import (
    PaymentReconciliationOutcomeOptions,
    PaymentReconciliationStatusOptions,
    PaymentReconciliationTypeOptions,
)
from care.users.models import User
from django.db import transaction
from django.db.models.signals import post_delete, post_save, pre_save
from django.dispatch import receiver

from care_odoo_community.resources.utils import format_name
from care_odoo_community.settings import plugin_settings
from care_odoo_community.tasks import sync_employee

logger = logging.getLogger(__name__)


def queue_employee_sync(user):
    """Staff records go to Odoo in the background, so an Odoo that is down never stops work in Care."""
    if plugin_settings.CARE_ODOO_HR_SYNC and not user.is_service_account:
        name = format_name(user)
        transaction.on_commit(partial(sync_employee.delay, str(user.external_id), name), robust=True)


# Care saves these on every sign-in or permission change. They say nothing about the employee
NOT_ABOUT_STAFF = {
    "last_login",
    "password",
    "password_changed_at",
    "cached_role_orgs",
    "role_org_ids",
    "preferences",
    "mfa_settings",
    "totp_secret",
}


@receiver(post_save, sender=User)
def sync_user_employee_to_odoo(sender, instance, update_fields=None, **kwargs):
    if not update_fields or set(update_fields) - NOT_ABOUT_STAFF:
        queue_employee_sync(instance)


@receiver(post_delete, sender=User)
def retire_user_employee_in_odoo(sender, instance, **kwargs):
    queue_employee_sync(instance)


@receiver([post_save, post_delete], sender=FacilityOrganizationUser)
def sync_department_change_to_odoo(sender, instance, **kwargs):
    """A user joined, left or changed role in a department. The first department makes them an employee."""
    queue_employee_sync(instance.user)


@receiver(post_save, sender=Invoice)
def queue_invoice(sender, instance, raw, update_fields, **kwargs):
    if raw or instance.deleted or not plugin_settings.CARE_ODOO_BILLING_SYNC:
        return
    if update_fields and "status" not in update_fields:
        return
    from care_odoo_community.billing import Operation, queue_document
    from care_odoo_community.resources.account_move.invoice import build_invoice_payload

    if instance.status == InvoiceStatusOptions.issued.value:
        queue_document(instance, Operation.INVOICE, build_invoice_payload)
    elif instance.status in INVOICE_CANCELLED_STATUS:
        queue_document(instance, Operation.CANCEL_INVOICE)


@receiver(pre_save, sender=PaymentReconciliation)
def protect_exported_payment(sender, instance, raw, update_fields, **kwargs):
    """An exported receipt is a financial record. Corrections use cancellation and reissue."""
    if raw or instance._state.adding or not plugin_settings.CARE_ODOO_BILLING_SYNC:
        return
    from care_odoo_community.connector.connector import CareValidationError
    from care_odoo_community.models import BillingEvent

    tracked = {
        "account",
        "target_invoice",
        "facility",
        "amount",
        "tendered_amount",
        "returned_amount",
        "issuer_type",
        "is_credit_note",
        "reconciliation_type",
        "payment_datetime",
        "location",
        "method",
        "reference_number",
        "outcome",
        "status",
        "deleted",
    }
    fields = [
        field
        for field in sender._meta.concrete_fields
        if field.name in tracked
        and (update_fields is None or field.name in update_fields or field.attname in update_fields)
    ]
    if (
        not fields
        or not BillingEvent.objects.filter(
            document_id=instance.external_id, operation=BillingEvent.Operation.PAYMENT
        ).exists()
    ):
        return
    before = sender._base_manager.get(pk=instance.pk)
    for field in fields:
        value = getattr(instance, field.attname)
        if field.name == "status" and value in (
            PaymentReconciliationStatusOptions.cancelled,
            PaymentReconciliationStatusOptions.entered_in_error,
        ):
            continue
        if getattr(before, field.attname) != field.to_python(value):
            raise CareValidationError("Cancel this payment and reissue it to change its financial details")


@receiver(post_save, sender=PaymentReconciliation)
def queue_payment(sender, instance, raw, **kwargs):
    if raw or instance.deleted or not plugin_settings.CARE_ODOO_BILLING_SYNC:
        return
    if instance.issuer_type != "patient" or instance.reconciliation_type == PaymentReconciliationTypeOptions.adjustment:
        return
    from care_odoo_community.billing import Operation, queue_document
    from care_odoo_community.resources.account_move_payment.payment import build_payment_payload

    if (
        instance.status == PaymentReconciliationStatusOptions.active
        and instance.outcome == PaymentReconciliationOutcomeOptions.complete
    ):
        queue_document(instance, Operation.PAYMENT, build_payment_payload)
    elif instance.status in (
        PaymentReconciliationStatusOptions.cancelled,
        PaymentReconciliationStatusOptions.entered_in_error,
    ):
        queue_document(instance, Operation.CANCEL_PAYMENT)
