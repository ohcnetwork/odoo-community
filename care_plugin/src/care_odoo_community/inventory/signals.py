"""Join CARE's stock transactions, including order-level cancellations and patient returns."""

from decimal import Decimal
from functools import partial

from care.emr.models.inventory_item import InventoryItem
from care.emr.models.location import FacilityLocation
from care.emr.models.medication_dispense import DispenseOrder, MedicationDispense
from care.emr.models.product import Product
from care.emr.models.supply_delivery import DeliveryOrder, SupplyDelivery
from care.emr.models.supply_request import RequestOrder, SupplyRequest
from care.emr.resources.medication.dispense.spec import MEDICATION_DISPENSE_CANCELLED_STATUSES
from django.db import transaction
from django.db.models import F
from django.db.models.signals import pre_delete, pre_save
from django.dispatch import receiver
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from care_odoo_community.inventory.credits import check_return_credit
from care_odoo_community.inventory.reservations import finish_dispense, reserve_dispense
from care_odoo_community.inventory.safety import record_prescription_cancel, validate_prescription
from care_odoo_community.inventory.tasks import send_stock_moves
from care_odoo_community.inventory.transfers import check_available, record_transfer, validate_transfer_route
from care_odoo_community.models import OdooStock, OdooStore, StockMove
from care_odoo_community.settings import plugin_settings

Action = StockMove.Action


def _managed_location(*ids):
    # Mapping a store locks out native receipts even before the first snapshot.
    # Existing installations may only have item-level mappings.
    return OdooStore.objects.filter(pk__in=ids).exists() or OdooStock.objects.filter(item__location_id__in=ids).exists()


def _changed(old, instance, *fields):
    return any(getattr(old, field) != getattr(instance, field) for field in fields)


@receiver(pre_save, sender=FacilityLocation)
def preserve_store(sender, instance, raw=False, **kwargs):
    if raw or not plugin_settings.CARE_ODOO_INVENTORY_SYNC or not instance.pk or not _managed_location(instance.pk):
        return
    old = FacilityLocation._base_manager.get(pk=instance.pk)
    if _changed(
        old, instance, "deleted", "external_id", "facility_id", "inventory_usage", "status", "parent_id", "mode"
    ):
        raise ValidationError("Cannot remove, move or repurpose this store. Contact the inventory team")


@receiver(pre_save, sender=InventoryItem)
def preserve_odoo_quantity(sender, instance, raw=False, update_fields=None, **kwargs):
    if raw or not plugin_settings.CARE_ODOO_INVENTORY_SYNC:
        return
    old = InventoryItem._base_manager.filter(pk=instance.pk).first() if instance.pk else None
    if not _managed_location(instance.location_id, old and old.location_id):
        return
    if not old:
        # CARE initializes the empty destination before a transfer line is saved.
        # New receipts and opening balances are created only by the snapshot importer.
        if (
            instance.net_content == 0
            and not instance.deleted
            and instance.status == "active"
            and not instance.created_by_id
            and transaction.get_connection().in_atomic_block
            and OdooStore.objects.filter(pk=instance.location_id).exists()
            and OdooStock.objects.filter(
                item__product_id=instance.product_id,
                item__location__facility_id=instance.location.facility_id,
                item__location__odoostore__isnull=False,
            ).exists()
        ):
            return
        raise ValidationError("Stock is added automatically on receipt. Ask the inventory team to check the delivery")
    if _changed(old, instance, "external_id", "deleted", "location_id", "product_id", "status"):
        raise ValidationError("Cannot remove, deactivate or remap managed inventory")
    # CARE's sync_inventory_item recomputes from native delivery history under
    # InventoryItemLock. Our signal has already debited/credited the locked row.
    if update_fields == {"net_content", "modified_date"} and transaction.get_connection().in_atomic_block:
        instance.net_content = old.net_content
    elif instance.net_content is None or Decimal(instance.net_content) != old.net_content:
        raise ValidationError("Ask the inventory team to check the stock count before adjusting this balance")


@receiver(pre_save, sender=Product)
def preserve_batch(sender, instance, raw=False, **kwargs):
    if raw or not plugin_settings.CARE_ODOO_INVENTORY_SYNC:
        return
    old = Product._base_manager.filter(pk=instance.pk).first() if instance.pk else None
    if (not old or old.facility_id != instance.facility_id) and OdooStore.objects.filter(
        location__facility_id=instance.facility_id
    ).exists():
        raise ValidationError("Create the Product Knowledge record first. Batches are added automatically on receipt")
    if not old or not OdooStock.objects.filter(item__product_id=instance.pk).exists():
        return
    # CARE's write spec can pass dates and prices as JSON strings.
    if _changed(
        old,
        instance,
        "external_id",
        "deleted",
        "facility_id",
        "status",
        "batch",
        "product_type",
        "product_knowledge_id",
        "standard_pack_size",
    ) or any(
        Product._meta.get_field(field).get_prep_value(getattr(instance, field)) != getattr(old, field)
        for field in ("expiration_date", "purchase_price")
    ):
        raise ValidationError(
            "Only the billing charge can be changed here. Ask the inventory team to correct the batch"
        )


@receiver(pre_save, sender=DeliveryOrder)
@receiver(pre_save, sender=RequestOrder)
@receiver(pre_save, sender=SupplyRequest)
def prevent_native_purchase(sender, instance, raw=False, **kwargs):
    if raw or not plugin_settings.CARE_ODOO_INVENTORY_SYNC:
        return
    old = sender._base_manager.filter(pk=instance.pk).first() if instance.pk else None
    order = instance.order if sender is SupplyRequest else instance
    previous = old.order if old and sender is SupplyRequest else old
    if not _managed_location(
        order and order.origin_id,
        order and order.destination_id,
        previous and previous.origin_id,
        previous and previous.destination_id,
    ):
        return
    if not order or instance.deleted:
        raise ValidationError("Cancel the linked order instead of deleting it")
    if old and (
        _changed(old, instance, "external_id", "deleted")
        or (sender is SupplyRequest and _changed(old, instance, "order_id", "item_id"))
        or (sender is DeliveryOrder and old.patient_id != instance.patient_id)
        or _changed(previous, order, "origin_id", "destination_id", "supplier_id")
    ):
        raise ValidationError("Cannot remove or change the patient, supplier or stores of a managed order")
    if sender is DeliveryOrder and order.patient_id and not order.origin_id and not order.supplier_id:
        if plugin_settings.CARE_ODOO_BILLING_SYNC and old and order.patient_invoice_id != old.patient_invoice_id:
            if old.patient_invoice_id:
                raise ValidationError("Cannot relink an existing patient return credit")
            check_return_credit(order)
        return
    validate_transfer_route(order)
    if sender is SupplyRequest and instance.item.facility_id not in (None, order.origin.facility_id):
        raise ValidationError("Choose a product from this facility")


@receiver(pre_delete, sender=MedicationDispense)
@receiver(pre_delete, sender=SupplyDelivery)
def preserve_movement_history(sender, instance, **kwargs):
    if not plugin_settings.CARE_ODOO_INVENTORY_SYNC:
        return
    if sender is MedicationDispense:
        managed = _managed_location(instance.item.location_id)
    else:
        order = instance.order
        managed = _managed_location(
            order and order.origin_id,
            order and order.destination_id,
            instance.supplied_inventory_item_id and instance.supplied_inventory_item.location_id,
        )
    if managed:
        raise ValidationError("Cancel the managed stock movement instead of deleting its history")


def _locked_stock(item_id):
    # The standard CARE writers already hold InventoryItemLock. A direct model write
    # outside an atomic block cannot safely save both the event and its source.
    if not transaction.get_connection().in_atomic_block:
        raise ValidationError("Use a CARE stock transaction for managed inventory")
    item = (
        InventoryItem.objects.select_for_update(of=("self",))
        .select_related("location", "product__product_knowledge")
        .get(pk=item_id)
    )
    stock = OdooStock.objects.filter(pk=item_id).first()
    if not stock:
        raise ValidationError(
            "Stock for this batch has not been confirmed. Ask the inventory team to check the receipt"
        )
    stock.item = item
    return stock


def _record_moves(stock, source_id, action, allocations):
    quantity = sum(allocations.values())
    if quantity <= 0 or quantity != int(quantity):
        raise ValidationError("Use a positive whole number of dispensing units")
    delta = -quantity if action == Action.CANCEL_RETURN else quantity
    if stock.item.net_content + delta < 0:
        raise ValidationError("Insufficient stock for this movement")
    StockMove.objects.bulk_create(
        [
            StockMove(stock=stock, source_id=source_id, dispense_id=dispense_id, action=action, quantity=amount)
            for dispense_id, amount in allocations.items()
        ]
    )
    InventoryItem.objects.filter(pk=stock.pk).update(net_content=F("net_content") + delta, modified_date=timezone.now())
    OdooStock.objects.filter(pk=stock.pk).update(revision=F("revision") + 1)
    transaction.on_commit(partial(send_stock_moves.delay, stock.pk), robust=True)


def _outstanding(stock, dispense_ids):
    """Remaining units per original dispense in issue order, including pending moves."""
    moves = StockMove.objects.filter(
        stock=stock,
        dispense_id__in=dispense_ids,
        action__in=[Action.DISPENSE, Action.CANCEL, Action.RETURN, Action.CANCEL_RETURN],
    ).order_by("id")
    result = {}
    for move in moves:
        sign = 1 if move.action in (Action.DISPENSE, Action.CANCEL_RETURN) else -1
        result[move.dispense_id] = result.get(move.dispense_id, Decimal(0)) + sign * move.quantity
    return result


def _validate_dispense(stock, instance):
    item = stock.item
    if (
        item.location_id != instance.location_id and instance.location_id not in item.location.parent_cache
    ) or item.location.facility_id != instance.encounter.facility_id:
        raise ValidationError("The selected item does not belong to this dispensing location")
    if instance.encounter.patient_id != instance.patient_id:
        raise ValidationError("The dispense and encounter must belong to the same patient")
    validate_prescription(stock, instance)
    check_available(stock, instance.quantity)


@receiver(pre_save, sender=MedicationDispense)
def record_dispense(sender, instance, raw=False, update_fields=None, **kwargs):
    if raw or not plugin_settings.CARE_ODOO_INVENTORY_SYNC:
        return
    if update_fields and update_fields <= {"charge_item", "modified_date", "updated_by"}:
        return
    previous = MedicationDispense.objects.select_related("item").get(pk=instance.pk) if instance.pk else None
    if not _managed_location(
        instance.location_id, instance.item_id and instance.item.location_id, previous and previous.item.location_id
    ):
        return
    if instance.deleted or not instance.item_id:
        raise ValidationError("Cancel the linked dispense instead of deleting its stock history")
    # CARE write specs serialize decimal values to strings before Django's field conversion.
    instance.quantity = Decimal(instance.quantity)
    if previous and (
        previous.item_id != instance.item_id
        or previous.quantity != instance.quantity
        or previous.location_id != instance.location_id
        or previous.patient_id != instance.patient_id
        or previous.encounter_id != instance.encounter_id
        or previous.external_id != instance.external_id
    ):
        raise ValidationError(
            "Cancel and recreate a dispense to change its item, patient, encounter, location or quantity"
        )
    if instance.order_id and (not previous or instance.order_id != previous.order_id):
        if not DispenseOrder.objects.filter(
            pk=instance.order_id,
            patient_id=instance.patient_id,
            facility_id=instance.encounter.facility_id,
            location_id=instance.location_id,
        ).exists():
            raise ValidationError("Choose a dispense order for the same patient, facility and location")
    if update_fields and "status" not in update_fields:
        return
    stock = _locked_stock(instance.item_id)
    cancelled = instance.status in MEDICATION_DISPENSE_CANCELLED_STATUSES
    if previous:
        if not MedicationDispense.objects.filter(pk=previous.pk, status=previous.status).exists():
            raise ValidationError("The dispense changed. Refresh it before continuing")
        if previous.status in MEDICATION_DISPENSE_CANCELLED_STATUSES:
            if not cancelled:
                raise ValidationError("Cannot reopen a cancelled dispense")
            return
        if not cancelled:
            if previous.authorizing_request_id != instance.authorizing_request_id:
                raise ValidationError("Cancel and recreate a dispense to change its medication request")
            validate_prescription(stock, instance, previous)
            if previous.status != instance.status and instance.status in {"in_progress", "completed"}:
                check_available(stock, 0)
                if instance.status == "completed":
                    finish_dispense(stock, instance, cancel=False)
            return
        if (
            previous.status != "completed"
            and StockMove.objects.filter(
                stock=stock, source_id=instance.external_id, action=Action.HOLD_DISPENSE
            ).exists()
        ):
            finish_dispense(stock, instance, cancel=True)
            record_prescription_cancel(instance, previous)
            return
        # Historical pre-upgrade preparations were already issued. Reverse them
        # like a completed dispense, never by creating a second native issue.
        outstanding = _outstanding(stock, [instance.external_id])
        if outstanding.get(instance.external_id) != instance.quantity:
            raise ValidationError("Cannot cancel an untracked dispense or one with patient returns")
        record_prescription_cancel(instance, previous)
        _record_moves(stock, instance.external_id, Action.CANCEL, {instance.external_id: instance.quantity})
    elif not cancelled:
        _validate_dispense(stock, instance)
        reserve_dispense(stock, instance)


def _allocate_return(stock, delivery):
    # CARE returns identify the patient and batch, without a dispense identifier.
    dispenses = MedicationDispense.objects.filter(
        item_id=stock.pk, patient_id=delivery.order.patient_id, status="completed"
    ).values("external_id")
    remaining = delivery.supplied_item_quantity
    allocations = {}
    for dispense_id, available in _outstanding(stock, dispenses).items():
        if available > 0:
            allocations[dispense_id] = min(remaining, available)
            remaining -= allocations[dispense_id]
        if remaining == 0:
            return allocations
    raise ValidationError("Return exceeds this patient's outstanding dispenses for this batch and store")


@receiver(pre_save, sender=SupplyDelivery)
def record_delivery(sender, instance, raw=False, update_fields=None, **kwargs):
    if raw or not plugin_settings.CARE_ODOO_INVENTORY_SYNC:
        return
    order = instance.order
    source = instance.supplied_inventory_item
    previous = (
        SupplyDelivery.objects.select_related("order", "supplied_inventory_item").get(pk=instance.pk)
        if instance.pk
        else None
    )
    if not _managed_location(
        order and order.origin_id,
        order and order.destination_id,
        source and source.location_id,
        previous and previous.order and previous.order.destination_id,
        previous and previous.order and previous.order.origin_id,
        previous and previous.supplied_inventory_item and previous.supplied_inventory_item.location_id,
    ):
        return
    # Never route a movement using unsaved edits to a cached order object.
    order = DeliveryOrder.objects.select_related("origin", "destination").filter(pk=instance.order_id).first()
    if not order or order.supplier_id or (previous and previous.order_id != order.pk):
        raise ValidationError("Keep the original delivery order. Contact the inventory team for supplier receipts")
    instance.order = order
    if instance.deleted:
        raise ValidationError("Cancel the linked delivery instead of deleting its stock history")
    if instance.supplied_item_quantity is None:
        raise ValidationError("A delivery quantity is required")
    instance.supplied_item_quantity = Decimal(instance.supplied_item_quantity)
    if order.origin_id:
        return record_transfer(instance, previous, order, update_fields)
    if not order.patient_id:
        raise ValidationError("Contact the inventory team to receive stock for this store")
    if not source or source.location_id != order.destination_id or source.product_id != instance.supplied_item_id:
        raise ValidationError("Return the same product to its original dispensing store")
    if previous and (
        previous.order_id != instance.order_id
        or previous.external_id != instance.external_id
        or previous.supplied_inventory_item_id != source.pk
        or previous.supplied_item_quantity != instance.supplied_item_quantity
    ):
        raise ValidationError("Cancel and recreate a return to change the batch, order or quantity")
    completed = instance.status == "completed"
    if completed and instance.supplied_item_condition != "normal":
        raise ValidationError("Confirm usable condition before restocking. Do not return damaged stock")
    if previous and previous.status in ("abandoned", "entered_in_error") and instance.status != previous.status:
        raise ValidationError("Cannot reopen a cancelled patient return")
    if previous and previous.status == "completed" and instance.status == "in_progress":
        raise ValidationError("Cannot reopen a completed patient return")
    if completed == bool(previous and previous.status == "completed"):
        return
    if update_fields and "status" not in update_fields:
        return
    stock = _locked_stock(source.pk)
    if stock.item.location_id != order.destination_id or stock.item.product_id != instance.supplied_item_id:
        raise ValidationError("Return the same product to its original dispensing store")
    if completed:
        allocations = _allocate_return(stock, instance)
        action = Action.RETURN
    else:
        allocations = dict(
            StockMove.objects.filter(stock=stock, source_id=instance.external_id, action=Action.RETURN).values_list(
                "dispense_id", "quantity"
            )
        )
        if not allocations or sum(allocations.values()) != instance.supplied_item_quantity:
            raise ValidationError("Cannot reverse an untracked patient return")
        action = Action.CANCEL_RETURN
    _record_moves(stock, instance.external_id, action, allocations)
