import logging
from decimal import InvalidOperation
from functools import partial

from django.db import transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone
from pydantic import ValidationError

from care_odoo_community.connector.connector import CareValidationError, OdooConnector, OdooError
from care_odoo_community.models import BillingEvent
from care_odoo_community.tasks import send_billing

logger = logging.getLogger(__name__)
Operation = BillingEvent.Operation
ROUTES = {
    Operation.INVOICE: ("api/account/move", "invoice"),
    Operation.PAYMENT: ("api/account/move/payment", "payment"),
    Operation.CANCEL_INVOICE: ("api/account/move/return", "invoice"),
    Operation.CANCEL_PAYMENT: ("api/account/move/payment/cancel", "payment"),
}


def queue_document(instance, operation, build_payload=None, *, dispatch=True):
    """The Django write and outbox entry share the request transaction."""
    if instance.facility_id != instance.account.facility_id:
        raise CareValidationError("The billing account must belong to this facility")
    account = instance.account.external_id
    if not build_payload:
        prior = Operation.INVOICE if operation == Operation.CANCEL_INVOICE else Operation.PAYMENT
        original = BillingEvent.objects.filter(document_id=instance.external_id, operation=prior).first()
        if not original:
            return False
        if original.account_id != account:
            raise CareValidationError("Use the original billing account to cancel this document")

    def snapshot():
        # CARE can pass JSON strings for money and dates to Django. Read the persisted
        # document in this transaction so the queue gets the exact database values.
        if build_payload:
            related = ["patient"] if operation == Operation.INVOICE else ["account__patient", "target_invoice"]
            stored = type(instance).objects.select_related("account", "facility", *related).get(pk=instance.pk)
            try:
                return build_payload(stored)
            except (ValidationError, InvalidOperation) as exc:
                # CARE otherwise returns Pydantic's input values, including patient data.
                logger.error("Invalid CARE %s data (%s)", operation, type(exc).__name__)
                if operation == Operation.INVOICE:
                    raise CareValidationError("Check the invoice charges and patient details") from None
                raise CareValidationError("Check the payment and patient details") from None
        return {"x_care_id": str(instance.external_id), "reason": instance.status}

    event, created = BillingEvent.objects.get_or_create(
        document_id=instance.external_id,
        operation=operation,
        defaults={
            "account_id": account,
            "payload": snapshot,
        },
    )
    if event.account_id != account:
        raise CareValidationError("Cancel this document and reissue it on the new account")
    if created and dispatch:
        transaction.on_commit(partial(send_billing.delay, str(account)), robust=True)
    return created


def flush_billing(account_id=None, limit=100):
    # Select only the oldest pending operation per account. The Odoo document
    # identity protects against workers racing or losing a response after commit.
    pending = BillingEvent.objects.filter(sent_at=None)
    if account_id:
        pending = pending.filter(account_id=account_id)
    blocked = set()
    sent = 0
    while sent < limit:
        earlier = pending.filter(account_id=OuterRef("account_id"), pk__lt=OuterRef("pk"))
        ready = pending.exclude(account_id__in=blocked).filter(~Exists(earlier)).order_by("pk")
        batch = list(ready[: limit - sent])
        if not batch:
            break
        for event in batch:
            # At cutover a payment may have arrived before its older invoice was imported.
            # Let only that exact invoice jump ahead, leaving unrelated account events in order.
            if event.operation == Operation.PAYMENT and (target := event.payload.get("journal_x_care_id")):
                prerequisite = pending.filter(
                    operation=Operation.INVOICE, document_id=target, account_id=event.account_id
                ).first()
                if prerequisite:
                    event = prerequisite
            endpoint, key = ROUTES[event.operation]
            try:
                response = OdooConnector.call_api(endpoint, event.payload)
                doc = response.get(key)
                if not isinstance(doc, dict) or type(doc.get("id")) is not int or doc["id"] < 1:
                    raise OdooError("Missing Odoo document acknowledgement")
            except OdooError:
                pending.filter(pk=event.pk).update(failed_at=timezone.now())
                logger.error("CARE billing event %d remains pending", event.pk)
                blocked.add(event.account_id)
                continue
            sent += pending.filter(pk=event.pk).update(
                sent_at=timezone.now(),
                failed_at=None,
                payload={},
                odoo_id=doc["id"],
                odoo_number=doc.get("name") or "",
            )
    return {"sent": sent, "pending": pending.count()}
