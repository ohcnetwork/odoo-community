"""Reserve an exact lot before dispatch. Odoo's free balance already excludes assigned moves."""

import logging
from decimal import Decimal
from functools import partial
from typing import Literal
from uuid import UUID

from care.emr.models.inventory_item import InventoryItem
from care.emr.models.supply_delivery import SupplyDelivery
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone
from pydantic import BaseModel, Field, ValidationError, model_validator

from care_odoo_community.connector.connector import OdooConnector, OdooError
from care_odoo_community.inventory.tasks import send_stock_moves
from care_odoo_community.models import OdooStock, OdooStore, StockMove

logger = logging.getLogger(__name__)
Action = StockMove.Action


class Confirmation(BaseModel):
    event_id: str
    move_id: int = Field(gt=0, strict=True)
    state: Literal["assigned"]
    available: Decimal = Field(ge=0, max_digits=20, decimal_places=6)


class Reservation(BaseModel):
    event_id: str = Field(pattern=r"^[a-f0-9-]{36}:transfer$")
    move_id: int = Field(gt=0, strict=True)
    facility_id: UUID
    product_id: UUID
    location_id: UUID
    destination_id: UUID
    order_id: UUID
    quantity: Decimal = Field(gt=0, max_digits=14, decimal_places=0)

    @property
    def source_id(self):
        return UUID(self.event_id.split(":")[0])

    @model_validator(mode="after")
    def validate_route(self):
        if self.event_id != f"{self.source_id}:transfer" or self.location_id == self.destination_id:
            raise ValueError("Invalid transfer reservation")
        return self


def movement_payload(move):
    item = move.stock.item
    payload = {
        "event_id": move.event_id,
        "facility_id": str(item.location.facility.external_id),
        "location_id": str(item.location.external_id),
        "product_id": str(item.product.external_id),
        "quantity": format(move.quantity, "f"),
    }
    if move.destination_id:
        payload["destination_id"] = str(move.destination.item.location.external_id)
        payload["order_id"] = str(move.order_id)
    else:
        payload["dispense_id"] = str(move.dispense_id)
        if move.return_order_id:
            payload["return_order_id"] = str(move.return_order_id)
    return payload


def reserve(stock, target, delivery):
    """The caller holds both inventory rows until the CARE delivery commits or rolls back."""
    # Do not let a synchronous reservation overtake an outstanding issue or reversal.
    if StockMove.objects.filter(
        Q(stock=stock, action__in=[Action.DISPENSE, Action.CANCEL_RETURN, Action.TRANSFER])
        | Q(destination=stock, action=Action.CANCEL_TRANSFER),
        sent_at=None,
    ).exists():
        raise OdooError("Wait for Odoo to confirm earlier withdrawals before dispatching this batch")
    destination, created = OdooStock.objects.get_or_create(item=target)
    if target.status != "active" or (created and target.net_content):
        raise OdooError("Reconcile the receiving store before dispatching this batch")
    move = StockMove(
        stock=stock,
        destination=destination,
        source_id=delivery.external_id,
        order_id=delivery.order.external_id,
        action=Action.RESERVE,
        quantity=delivery.supplied_item_quantity,
    )
    response = OdooConnector.call_api("api/care/inventory/reserve", movement_payload(move))
    try:
        ack = Confirmation.model_validate(response)
    except ValidationError as exc:
        raise OdooError("Odoo did not confirm the stock reservation") from exc
    if ack.event_id != move.event_id:
        raise OdooError("Odoo confirmed a different transfer reservation")
    move.reserved_move_id = ack.move_id
    move.sent_at = timezone.now()
    move.save()
    # A more recent Odoo withdrawal may have reduced the free balance since the last snapshot.
    available = min(stock.item.net_content - move.quantity, int(ack.available))
    InventoryItem.objects.filter(pk=stock.pk).update(net_content=available, modified_date=timezone.now())
    OdooStock.objects.filter(pk__in=[stock.pk, target.pk]).update(revision=F("revision") + 1)


def check_reservations(reservations, managed, revisions):
    """Called under inventory row locks. Reject missing or altered holds, even after a stale HTTP response."""
    remote = {r.source_id: r for r in reservations}
    if len(remote) != len(reservations) or len({r.move_id for r in reservations}) != len(remote):
        raise OdooError("Duplicate Odoo transfer reservation")
    deliveries = dict(
        SupplyDelivery.objects.filter(
            status="in_progress",
            supplied_inventory_item_id__in=managed,
            order__origin_id=F("supplied_inventory_item__location_id"),
            order__origin__odoostore__isnull=False,
            order__destination__odoostore__isnull=False,
        ).values_list("external_id", "supplied_inventory_item_id")
    )
    invalid = set()
    holds = StockMove.objects.filter(action=Action.RESERVE).select_related(
        "stock__item__location__facility", "stock__item__product", "destination__item__location"
    )
    for hold in holds:
        source = deliveries.pop(hold.source_id, None)
        actual = remote.pop(hold.source_id, None)
        expected = Reservation(**movement_payload(hold), move_id=hold.reserved_move_id)
        if source != hold.stock_id or actual != expected:
            invalid.add(hold.stock_id)
    invalid.update(deliveries.values())
    invalid = {pk for pk in invalid if managed[pk] == revisions.get(pk)}
    if invalid:
        logger.error("Missing or inconsistent Odoo transfer reservations on %d stock items", len(invalid))
    return invalid, remote


def recover_orphans(remote, managed, revisions):
    """An HTTP timeout or later CARE rollback can leave Odoo assigned with no CARE delivery.

    Dispatch locks the source before sending. The snapshot has now locked the same row, so a
    fresh read can distinguish rollback from an uncommitted dispatch. Never release a reservation
    for a known delivery, including a receipt or cancellation whose acknowledgement is in flight.
    """
    if not remote:
        return
    known = set(SupplyDelivery._base_manager.filter(external_id__in=remote).values_list("external_id", flat=True))
    known.update(StockMove.objects.filter(source_id__in=remote).values_list("source_id", flat=True))
    missing = [hold for key, hold in remote.items() if key not in known]
    if not missing:
        return
    stores = {
        (facility, location): pk
        for pk, facility, location in OdooStore.objects.values_list(
            "pk", "location__facility__external_id", "location__external_id"
        )
    }
    stocks = {
        (location, product): pk
        for pk, location, product in OdooStock.objects.filter(
            item__product__external_id__in=[r.product_id for r in missing]
        ).values_list("pk", "item__location_id", "item__product__external_id")
    }
    for hold in missing:
        source = stocks.get((stores.get((hold.facility_id, hold.location_id)), hold.product_id))
        target = stocks.get((stores.get((hold.facility_id, hold.destination_id)), hold.product_id))
        if not source or source not in revisions or managed.get(source) != revisions[source] or not target:
            continue
        # A durable release also prevents a later retry from reusing the cancelled identity.
        StockMove.objects.create(
            stock_id=source,
            destination_id=target,
            source_id=hold.source_id,
            order_id=hold.order_id,
            action=Action.RELEASE,
            reserved_move_id=hold.move_id,
            quantity=hold.quantity,
        )
        transaction.on_commit(partial(send_stock_moves.delay, source), robust=True)
        logger.warning("Queued release of an Odoo reservation without a committed CARE delivery")
