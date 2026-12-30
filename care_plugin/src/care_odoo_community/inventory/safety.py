"""Clinical and custody checks for CARE's locked, Odoo-managed stock writers."""

from uuid import uuid4

from care.emr.models.medication_dispense import MedicationDispense
from care.emr.models.medication_request import MedicationRequest, MedicationRequestPrescription
from care.emr.models.supply_delivery import SupplyDelivery
from care.emr.resources.medication.dispense.spec import MEDICATION_DISPENSE_CANCELLED_STATUSES
from care.security.authorization import AuthorizationController
from django.db import connection
from rest_framework.exceptions import PermissionDenied, ValidationError

from care_odoo_community.settings import plugin_settings


def validate_transfer_staff(instance, previous, order, status):
    """CARE normally allows writers at either end. Check custody at the relevant end."""
    if not plugin_settings.CARE_ODOO_SEPARATE_TRANSFER_STAFF:
        return
    if previous and previous.created_by_id != instance.created_by_id:
        raise ValidationError("Cannot change the dispatcher of a managed transfer")
    if not previous:
        actor, store = instance.created_by, order.origin
    elif previous.status == "in_progress" and status == "completed":
        actor, store = instance.updated_by, order.destination
        if (
            not previous.created_by_id
            or SupplyDelivery.objects.filter(order=order, created_by_id=instance.updated_by_id).exists()
        ):
            raise PermissionDenied("A different member of staff must receive this transfer")
    else:
        return
    if (
        not actor
        or not actor.is_active
        or not AuthorizationController.call("can_write_facility_supply_delivery", actor, store)
    ):
        raise PermissionDenied("Transfer permission is required at this store")


def _batch_id():
    # CARE saves each lot in a nested savepoint within one PostgreSQL transaction.
    # A transaction-local nonce distinguishes split lots and cancel/replace batches
    # from later HTTP retries, even if the client repeats the same order and timestamp.
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT COALESCE(NULLIF(current_setting('care_odoo.fill_batch', true), ''), "
            "set_config('care_odoo.fill_batch', %s, true))",
            [str(uuid4())],
        )
        return cursor.fetchone()[0]


def record_prescription_cancel(instance, previous):
    # CARE clears the authorizing request before saving a cancellation. Preserve
    # the link only in server-side metadata for a replacement in this transaction.
    if previous.authorizing_request_id and previous.order_id:
        instance.meta = {
            **(previous.meta or {}),
            "care_odoo_cancel": {"batch": _batch_id(), "request": previous.authorizing_request_id},
        }


def _correction(instance, request, batch):
    if not instance.order_id or not instance.created_by_id:
        return False
    return MedicationDispense.objects.filter(
        order_id=instance.order_id,
        updated_by_id=instance.created_by_id,
        status__in=MEDICATION_DISPENSE_CANCELLED_STATUSES,
        meta__care_odoo_cancel={"batch": batch, "request": request.pk},
    ).exists()


def _split_lot(instance, fills, batch):
    # CARE's pharmacy sends one preparation per selected lot, with the same
    # fully_dispensed flag on every line. Never extend a completed handover.
    if not (
        instance.status == "preparation" and instance.order_id and instance.created_by_id and instance.when_prepared
    ):
        return False
    siblings = fills.filter(
        meta__care_odoo_batch=batch,
        status="preparation",
        order_id=instance.order_id,
        created_by_id=instance.created_by_id,
        when_prepared=instance.when_prepared,
        item__product__product_knowledge_id=instance.item.product.product_knowledge_id,
    )
    return (
        siblings.filter(meta__care_odoo_final=True).exists()
        and not siblings.filter(item__product_id=instance.item.product_id).exists()
    )


def _check_product(instance, request, knowledge):
    if request.requested_product_id:
        if request.requested_product_id == knowledge.pk:
            return
    else:
        medication = request.medication or {}
        if not medication.get("code") or not medication.get("system"):
            raise ValidationError("The medication request does not identify a prescribed product")
        if all(medication[key] == (knowledge.code or {}).get(key) for key in ("system", "code")):
            return
    substitution = instance.substitution or {}
    if (
        substitution.get("was_substituted") is not True
        or not substitution.get("substitution_type")
        or substitution["substitution_type"] == "N"
        or not substitution.get("reason")
    ):
        raise ValidationError("Choose the prescribed product or record the substitution and reason")


def validate_prescription(stock, instance, previous=None):
    """Run under CARE's inventory lock, before reserving or handing over medication."""
    final = getattr(instance, "_fully_dispensed", None)
    if previous:
        if previous.status == "completed" and instance.status != "completed":
            raise ValidationError("Cancel the completed dispense instead of reopening it")
        if previous.status == instance.status and previous.substitution == instance.substitution and final is None:
            return

    if not previous and instance.order_id:
        # CARE resolves a retried create_dispense_order to the same order. Under
        # the item lock, also reject a second line for a partial or OTC issue.
        duplicates = MedicationDispense.objects.filter(
            order_id=instance.order_id,
            item_id=instance.item_id,
            authorizing_request_id=instance.authorizing_request_id,
        ).exclude(status__in=MEDICATION_DISPENSE_CANCELLED_STATUSES)
        if final is True and instance.authorizing_request_id:
            # A deliberate final supply after a handed-over partial is a
            # separate action. The request lock below permits only one final.
            duplicates = duplicates.exclude(status="completed", meta__care_odoo_final=False)
        if duplicates.exists():
            raise ValidationError("This order already includes this batch. Check the existing dispense before retrying")
        # A fresh submission from the standard checkout may have a different
        # order key. The lock on this shelf and lot serializes competing saves.
        # Completed partial fills and other lots in a split fill are independent.
        if MedicationDispense.objects.filter(
            patient_id=instance.patient_id,
            encounter_id=instance.encounter_id,
            authorizing_request_id=instance.authorizing_request_id,
            item_id=instance.item_id,
            status__in=["preparation", "in_progress", "on_hold"],
        ).exists():
            raise ValidationError("This batch is already being prepared for this patient. Check the existing order")

    product = stock.item.product
    knowledge = product.product_knowledge
    if not instance.authorizing_request_id:
        if plugin_settings.CARE_ODOO_REQUIRE_PRESCRIPTION and "medication" in (
            product.product_type,
            knowledge.product_type,
        ):
            approved = plugin_settings.CARE_ODOO_NONPRESCRIPTION_KNOWLEDGE_IDS.lower().split(",")
            if str(knowledge.external_id) not in {value.strip() for value in approved}:
                raise ValidationError("Select an active prescription before dispensing this medication")
        return

    # Two counters can issue different lots at once. Serialize on the medication
    # request itself and use the locked instance for CARE's subsequent status save.
    request = (
        MedicationRequest.objects.select_for_update()
        .filter(
            pk=instance.authorizing_request_id,
            patient_id=instance.patient_id,
            encounter_id=instance.encounter_id,
            status="active",
            do_not_perform=False,
            deleted=False,
        )
        .first()
    )
    if not request or request.intent in {"proposal", "plan"} or request.dispense_status == "declined":
        raise ValidationError("An active medication request for this patient and encounter is required")
    _check_product(instance, request, knowledge)
    instance.authorizing_request = request

    batch = _batch_id() if not previous else None
    correction = not previous and request.dispense_status == "incomplete" and _correction(instance, request, batch)
    if request.prescription_id:
        # The CARE pharmacy may mark the prescription completed in the same
        # batch as preparation. Its already-approved lots can still be handed over.
        allowed = ["active", "completed"] if previous or correction else ["active"]
        if (
            not MedicationRequestPrescription.objects.select_for_update()
            .filter(
                pk=request.prescription_id,
                patient_id=request.patient_id,
                encounter_id=request.encounter_id,
                status__in=allowed,
                deleted=False,
            )
            .exists()
        ):
            raise ValidationError("The linked prescription is not active for this patient and encounter")

    fills = MedicationDispense.objects.filter(authorizing_request=request).exclude(
        status__in=MEDICATION_DISPENSE_CANCELLED_STATUSES
    )
    # Cancelling one partial line sets the shared request to incomplete in CARE.
    # A remaining final fill still closes it, even if that was a different batch.
    complete = request.dispense_status == "complete" or fills.filter(meta__care_odoo_final=True).exists()
    if complete and (
        final is False
        or (not previous and (request.dispense_status != "complete" or not _split_lot(instance, fills, batch)))
    ):
        raise ValidationError(
            "This request has already been fully dispensed. Use a new medication request for a refill"
        )

    if not previous:
        instance.meta = {**(instance.meta or {}), "care_odoo_batch": batch, "care_odoo_final": final is not False}
        if final is None:
            # An omitted flag must not leave an unlimited number of fills open.
            # Explicit partials and final fills are saved by CARE's native writer.
            request.dispense_status = "complete"
            request.save(update_fields=["dispense_status", "modified_date"])
    elif final is True:
        instance.meta = {**(previous.meta or {}), "care_odoo_final": True}
