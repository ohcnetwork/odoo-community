"""Join CARE's stock transactions, including order-level cancellations and patient returns."""

from datetime import timedelta
from decimal import Decimal
from functools import partial

from care.emr.models.inventory_item import InventoryItem
from care.emr.models.medication_dispense import MedicationDispense
from care.emr.models.product import Product
from care.emr.models.supply_delivery import DeliveryOrder, SupplyDelivery
from care.emr.models.supply_request import RequestOrder, SupplyRequest
from care.emr.resources.medication.dispense.spec import MEDICATION_DISPENSE_CANCELLED_STATUSES
from django.db import transaction
from django.db.models import F
from django.db.models.signals import pre_save
from django.dispatch import receiver
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from care_odoo_community.inventory.tasks import send_stock_moves
from care_odoo_community.models import OdooStock, StockMove
from care_odoo_community.settings import plugin_settings

Action = StockMove.Action


@receiver(pre_save, sender=InventoryItem)
def preserve_odoo_quantity(sender, instance, raw=False, **kwargs):
    # CARE recomputes net_content from native deliveries after each dispense. For a
    # managed row, the locked database balance already includes the outbox movement.
    if raw or not plugin_settings.CARE_ODOO_INVENTORY_SYNC:
        return
    stock = OdooStock.objects.select_related("item").filter(pk=instance.pk).first() if instance.pk else None
    if stock:
        if (
            instance.deleted
            or instance.location_id != stock.item.location_id
            or instance.product_id != stock.item.product_id
        ):
            raise ValidationError("Cannot remove or remap managed inventory")
        instance.net_content = stock.item.net_content
    elif instance.net_content and _managed_location(instance.location_id):
        raise ValidationError("Only Odoo can add inventory to this store")


@receiver(pre_save, sender=Product)
def preserve_batch(sender, instance, raw=False, update_fields=None, **kwargs):
    if raw or not instance.pk or not plugin_settings.CARE_ODOO_INVENTORY_SYNC:
        return
    if update_fields and update_fields.isdisjoint({"batch", "facility", "facility_id", "expiration_date", "deleted"}):
        return
    old = Product.objects.filter(pk=instance.pk, inventoryitem__odoostock__isnull=False).first()
    if not old:
        return
    expiry = Product._meta.get_field("expiration_date").get_prep_value(instance.expiration_date)
    if (
        instance.deleted
        or instance.facility_id != old.facility_id
        or (instance.batch or {}).get("lot_number") != (old.batch or {}).get("lot_number")
        or (old.expiration_date and (not expiry or expiry > old.expiration_date))
    ):
        raise ValidationError("Cannot change a managed batch or extend its expiry in CARE")


def _managed_location(*location_ids):
    return OdooStock.objects.filter(item__location_id__in=location_ids).exists()


@receiver(pre_save, sender=DeliveryOrder)
@receiver(pre_save, sender=RequestOrder)
@receiver(pre_save, sender=SupplyRequest)
def prevent_native_purchase(sender, instance, raw=False, **kwargs):
    if raw or not plugin_settings.CARE_ODOO_INVENTORY_SYNC:
        return
    order = instance.order if sender is SupplyRequest else instance
    if sender is DeliveryOrder and instance.pk:
        old = DeliveryOrder.objects.get(pk=instance.pk)
        if (
            old.patient_id != instance.patient_id or old.destination_id != instance.destination_id
        ) and _managed_location(old.destination_id, instance.destination_id):
            raise ValidationError("Cannot change the patient or store of a managed delivery order")
    if order and not getattr(order, "patient_id", None) and _managed_location(order.origin_id, order.destination_id):
        raise ValidationError("Manage purchases, receipts and transfers for this store in Odoo")


def _locked_stock(item_id):
    # The standard CARE writers already hold InventoryItemLock. A direct model write
    # outside an atomic block cannot safely save both the event and its source.
    if not transaction.get_connection().in_atomic_block:
        raise ValidationError("Use a CARE stock transaction for managed inventory")
    item = InventoryItem.objects.select_for_update(of=("self",)).select_related("location", "product").get(pk=item_id)
    stock = OdooStock.objects.filter(pk=item_id).first()
    if not stock:
        raise ValidationError("This inventory item is not linked to Odoo")
    stock.item = item
    return stock


def _record_moves(stock, source_id, action, allocations):
    quantity = sum(allocations.values())
    if quantity <= 0 or quantity != int(quantity):
        raise ValidationError("Use a positive whole number of dispensing units")
    delta = -quantity if action in (Action.DISPENSE, Action.CANCEL_RETURN) else quantity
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
    moves = StockMove.objects.filter(stock=stock, dispense_id__in=dispense_ids).order_by("id")
    result = {}
    for move in moves:
        sign = 1 if move.action in (Action.DISPENSE, Action.CANCEL_RETURN) else -1
        result[move.dispense_id] = result.get(move.dispense_id, Decimal(0)) + sign * move.quantity
    return result


def _validate_dispense(stock, instance):
    now = timezone.now()
    max_age = timedelta(seconds=plugin_settings.CARE_ODOO_STOCK_MAX_AGE_SECONDS)
    if not stock.synced_at or now - stock.synced_at > max_age:
        raise ValidationError("Refresh stock from Odoo before dispensing")
    item = stock.item
    if item.location_id != instance.location_id and instance.location_id not in item.location.parent_cache:
        raise ValidationError("The selected item does not belong to this dispensing location")
    product = item.product
    if (
        item.location.facility_id != instance.encounter.facility_id
        or item.location.facility_id != product.facility_id
        or item.location.status != "active"
        or item.location.deleted
        or item.location.inventory_usage != "store"
        or item.status != "active"
        or product.status != "active"
        or product.deleted
        or (product.expiration_date and product.expiration_date <= now)
    ):
        raise ValidationError("This Odoo stock is unavailable for dispensing")
    pending = StockMove.objects.filter(stock=stock, sent_at=None)
    if pending.filter(failed_at__isnull=False).exists():
        raise ValidationError("Resolve failed Odoo stock movements before dispensing")
    credits = pending.filter(action__in=[Action.CANCEL, Action.RETURN]).values_list("quantity", flat=True)
    if item.net_content - sum(credits) < instance.quantity:
        raise ValidationError("Wait for Odoo to confirm returned stock before dispensing")


@receiver(pre_save, sender=MedicationDispense)
def record_dispense(sender, instance, raw=False, update_fields=None, **kwargs):
    if raw or not plugin_settings.CARE_ODOO_INVENTORY_SYNC:
        return
    if update_fields and update_fields <= {"charge_item", "modified_date", "updated_by"}:
        return
    previous = MedicationDispense.objects.select_related("item").get(pk=instance.pk) if instance.pk else None
    if not _managed_location(instance.item_id and instance.item.location_id, previous and previous.item.location_id):
        return
    # CARE write specs serialize decimal values to strings before Django's field conversion.
    instance.quantity = Decimal(instance.quantity)
    if previous and (
        previous.item_id != instance.item_id
        or previous.quantity != instance.quantity
        or previous.location_id != instance.location_id
        or previous.patient_id != instance.patient_id
        or previous.external_id != instance.external_id
    ):
        raise ValidationError("Cancel and recreate a dispense to change its item, patient, location or quantity")
    if update_fields and update_fields.isdisjoint({"status", "deleted"}):
        return
    stock = _locked_stock(instance.item_id)
    cancelled = instance.deleted or instance.status in MEDICATION_DISPENSE_CANCELLED_STATUSES
    if previous:
        if previous.status in MEDICATION_DISPENSE_CANCELLED_STATUSES:
            if not cancelled:
                raise ValidationError("Cannot reopen a cancelled dispense")
            return
        if not cancelled:
            return
        outstanding = _outstanding(stock, [instance.external_id])
        if outstanding.get(instance.external_id) != instance.quantity:
            raise ValidationError("Cannot cancel an untracked dispense or one with patient returns")
        action = Action.CANCEL
    else:
        if cancelled:
            return
        _validate_dispense(stock, instance)
        action = Action.DISPENSE
    _record_moves(stock, instance.external_id, action, {instance.external_id: instance.quantity})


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
def record_patient_return(sender, instance, raw=False, update_fields=None, **kwargs):
    if raw or not plugin_settings.CARE_ODOO_INVENTORY_SYNC:
        return
    order = instance.order
    source = instance.supplied_inventory_item
    previous = SupplyDelivery.objects.select_related("order").get(pk=instance.pk) if instance.pk else None
    if not _managed_location(
        order and order.origin_id,
        order and order.destination_id,
        source and source.location_id,
        previous and previous.order and previous.order.destination_id,
    ):
        return
    if not order or not order.patient_id or order.origin_id:
        raise ValidationError("Manage receipts and transfers for this store in Odoo")
    if not source or source.location_id != order.destination_id or source.product_id != instance.supplied_item_id:
        raise ValidationError("Return the same product to its original dispensing store")
    if instance.supplied_item_quantity is None:
        raise ValidationError("Return quantity is required")
    instance.supplied_item_quantity = Decimal(instance.supplied_item_quantity)
    if previous and (
        previous.order_id != instance.order_id
        or previous.external_id != instance.external_id
        or previous.supplied_inventory_item_id != source.pk
        or previous.supplied_item_quantity != instance.supplied_item_quantity
    ):
        raise ValidationError("Cancel and recreate a return to change the batch, order or quantity")
    completed = instance.status == "completed" and not instance.deleted
    if completed and instance.supplied_item_condition != "normal":
        raise ValidationError("Confirm usable condition before restocking. Do not return damaged stock")
    if previous and previous.status in ("abandoned", "entered_in_error") and instance.status != previous.status:
        raise ValidationError("Cannot reopen a cancelled patient return")
    if previous and previous.status == "completed" and instance.status == "in_progress":
        raise ValidationError("Cannot reopen a completed patient return")
    if completed == bool(previous and previous.status == "completed"):
        return
    if update_fields and update_fields.isdisjoint({"status", "deleted"}):
        return
    stock = _locked_stock(source.pk)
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
