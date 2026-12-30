"""Join CARE's locked, two-stage store transfers without crediting unconfirmed stock."""

from datetime import timedelta
from functools import partial

from care.emr.models.inventory_item import InventoryItem
from care.emr.resources.inventory.inventory_item.create_inventory_item import create_inventory_item
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from care_odoo_community.inventory.reservations import pending_credits, reserve
from care_odoo_community.inventory.safety import validate_transfer_staff
from care_odoo_community.inventory.tasks import send_stock_moves
from care_odoo_community.models import OdooStock, OdooStore, StockMove
from care_odoo_community.settings import plugin_settings

Action = StockMove.Action
CANCELLED = {"abandoned", "entered_in_error"}


def validate_transfer_route(order):
    origin, destination = order.origin_id, order.destination_id
    if (
        not origin
        or origin == destination
        or order.supplier_id
        or getattr(order, "patient_id", None)
        or order.origin.facility_id != order.destination.facility_id
        or OdooStore.objects.filter(
            location_id__in=[origin, destination],
            location__status="active",
            location__deleted=False,
            location__inventory_usage="store",
        ).count()
        != 2
    ):
        raise ValidationError(
            "Transfer between two active stores in this facility. Contact the inventory team for purchases or receipts"
        )


def check_available(stock, quantity, *, other_item_id=None):
    """A completed transfer already holds its quantity. A new debit needs spendable units."""
    now = timezone.now()
    if not stock.synced_at or now - stock.synced_at > timedelta(
        seconds=plugin_settings.CARE_ODOO_STOCK_MAX_AGE_SECONDS
    ):
        raise ValidationError("Stock is out of date. Refresh stock before continuing or contact the inventory team")
    if stock.removal_date and stock.removal_date <= now:
        raise ValidationError("This batch has reached its removal date. Choose another batch")
    item = stock.item
    product = item.product
    if (
        item.location.facility_id != product.facility_id
        or item.location.status != "active"
        or item.location.deleted
        or item.location.inventory_usage != "store"
        or item.status != "active"
        or product.status != "active"
        or product.deleted
        or (product.expiration_date and product.expiration_date <= now)
        or (
            OdooStore.objects.filter(pk=item.location_id).exists()
            and (product.product_knowledge.deleted or product.product_knowledge.status != "active")
        )
    ):
        raise ValidationError("This stock is unavailable for dispensing or transfer. Choose another active batch")
    touched = [stock.pk, other_item_id]
    pending = StockMove.objects.filter(Q(stock_id__in=touched) | Q(destination_id__in=touched), sent_at=None)
    if pending.filter(failed_at__isnull=False).exists():
        raise ValidationError("Ask the inventory team to resolve failed stock movements before using this batch")
    if item.net_content - pending_credits(stock) < quantity:
        raise ValidationError("Insufficient confirmed stock. Refresh the available balance or choose another batch")


def _lock_transfer_items(order, source):
    if not transaction.get_connection().in_atomic_block:
        raise ValidationError("Use a CARE stock transaction for managed inventory")
    # The API normally creates the empty destination and locks both rows before save.
    # Use the same order for direct transactional writes and read the committed identities again.
    destination = create_inventory_item(source.product, order.destination)
    items = {
        item.pk: item
        for item in InventoryItem.objects.select_related("product__product_knowledge", "location")
        .select_for_update(of=("self",))
        .filter(pk__in=[source.pk, destination.pk])
        .order_by("pk")
    }
    origin = items.get(source.pk)
    target = items.get(destination.pk)
    if (
        not origin
        or not target
        or origin.location_id != order.origin_id
        or origin.product_id != target.product_id
        or target.location_id != order.destination_id
        or origin.product.facility_id != order.origin.facility_id
    ):
        raise ValidationError("Transfer the same batch from the exact linked store")
    stock = OdooStock.objects.filter(pk=origin.pk).first()
    if not stock:
        raise ValidationError("Choose a batch with a confirmed balance at the sending store")
    stock.item = origin
    return stock, target


def _validate_line(instance, previous, order):
    source = instance.supplied_inventory_item
    quantity = instance.supplied_item_quantity
    if (
        not source
        or source.location_id != order.origin_id
        or (instance.supplied_item_id and instance.supplied_item_id != source.product_id)
        or not quantity
        or quantity <= 0
        or quantity != int(quantity)
    ):
        raise ValidationError("Select whole units of the original batch at the sending store")
    if instance.supply_request_id:
        request = instance.supply_request
        if (
            not request.order_id
            or request.order.origin_id != order.origin_id
            or request.order.destination_id != order.destination_id
            or request.item_id != source.product.product_knowledge_id
        ):
            raise ValidationError("The supply request must match this transfer and product")
    if previous and (
        previous.order_id != order.pk
        or previous.external_id != instance.external_id
        or previous.supplied_inventory_item_id != source.pk
        or previous.supplied_item_id != instance.supplied_item_id
        or previous.supply_request_id != instance.supply_request_id
        or previous.supplied_item_quantity != quantity
        or previous.supplied_item_pack_size != instance.supplied_item_pack_size
        or previous.supplied_item_pack_quantity != instance.supplied_item_pack_quantity
    ):
        raise ValidationError("Cancel and recreate a transfer to change its source, quantity or order")


def record_transfer(instance, previous, order, update_fields):
    """Hold on dispatch, export once on receipt, reverse only the original transfer."""
    validate_transfer_route(order)
    _validate_line(instance, previous, order)
    quantity = instance.supplied_item_quantity
    status = instance.status
    condition = instance.supplied_item_condition
    if previous and update_fields:
        if "status" not in update_fields:
            status = previous.status
        if "supplied_item_condition" not in update_fields:
            condition = previous.supplied_item_condition
    if status not in CANCELLED and condition == "damaged":
        raise ValidationError("Report damaged stock to the inventory team before completing a transfer")
    if status == "completed" and condition != "normal":
        raise ValidationError("Confirm usable condition before receiving stock")
    stock, target = _lock_transfer_items(order, instance.supplied_inventory_item)
    validate_transfer_staff(instance, previous, order, status)
    if previous:
        # Direct transactional saves can race before the inventory locks were acquired.
        if not type(previous).objects.filter(pk=previous.pk, status=previous.status).exists():
            raise ValidationError("The transfer changed. Refresh it before continuing")
        if previous.status == status:
            return
    if not previous:
        if status != "in_progress" or order.status in CANCELLED | {"completed"}:
            raise ValidationError("Dispatch the transfer before receiving it")
        check_available(stock, quantity, other_item_id=target.pk)
        reserve(stock, target, instance)
        return

    route = {
        "stock_id": stock.pk,
        "destination_id": target.pk,
        "order_id": order.external_id,
        "source_id": instance.external_id,
        "quantity": quantity,
    }
    if previous.status == "in_progress" and status in CANCELLED | {"completed"}:
        action = Action.RELEASE
        if status == "completed":
            if target.status != "active" or order.status in CANCELLED:
                raise ValidationError("Cannot receive stock on a cancelled transfer or inactive inventory item")
            check_available(stock, 0, other_item_id=target.pk)
            action = Action.TRANSFER
        # Receipt and release are mutually exclusive terminal decisions for one native move.
        if not StockMove.objects.filter(**route, action=Action.RESERVE).update(action=action, sent_at=None):
            raise ValidationError("No matching stock reservation. Ask the inventory team to check this transfer")
    elif previous.status == "completed" and status in CANCELLED:
        destination = OdooStock.objects.filter(pk=target.pk).first()
        original = StockMove.objects.filter(**route, action=Action.TRANSFER).first()
        if (
            not original
            or not original.sent_at
            or not destination
            or not destination.synced_at
            or destination.synced_at < original.sent_at
        ):
            raise ValidationError("Wait for transfer confirmation and refresh the receiving store before reversing")
        destination.item = target
        check_available(destination, quantity, other_item_id=stock.pk)
        InventoryItem.objects.filter(pk=target.pk).update(
            net_content=F("net_content") - quantity, modified_date=timezone.now()
        )
        StockMove.objects.create(**route, action=Action.CANCEL_TRANSFER)
    else:
        raise ValidationError("Cannot reopen a completed or cancelled transfer")

    # Credit only after an acknowledged move or release and a fresh snapshot.
    OdooStock.objects.filter(pk__in=[stock.pk, target.pk]).update(revision=F("revision") + 1)
    transaction.on_commit(partial(send_stock_moves.delay, stock.pk), robust=True)
