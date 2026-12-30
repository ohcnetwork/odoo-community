"""Reserve an exact lot before dispensing or dispatch. Odoo's free balance already excludes assigned moves."""

import logging
from decimal import Decimal
from functools import partial
from typing import Literal
from uuid import UUID

from care.emr.models.inventory_item import InventoryItem
from care.emr.models.medication_dispense import MedicationDispense
from care.emr.models.supply_delivery import SupplyDelivery
from django.db import transaction
from django.db.models import F, Q, Sum
from django.utils import timezone
from pydantic import BaseModel, Field, ValidationError, model_validator

from care_odoo_community.connector.connector import CareValidationError, OdooConnector, OdooError
from care_odoo_community.inventory.tasks import send_stock_moves
from care_odoo_community.models import OdooStock, StockMove

logger = logging.getLogger(__name__)
Action = StockMove.Action


class Confirmation(BaseModel):
    event_id: str
    move_id: int = Field(gt=0, strict=True)
    state: Literal["assigned"]
    available: Decimal = Field(ge=0, max_digits=20, decimal_places=6)


class Reservation(BaseModel):
    event_id: str = Field(pattern=r"^[a-f0-9-]{36}:(transfer|dispense)$")
    move_id: int = Field(gt=0, strict=True)
    facility_id: UUID
    product_id: UUID
    location_id: UUID
    destination_id: UUID | None = None
    order_id: UUID | None = None
    dispense_id: UUID | None = None
    quantity: Decimal = Field(gt=0, max_digits=14, decimal_places=0)

    @property
    def source_id(self):
        return UUID(self.event_id.split(":")[0])

    @model_validator(mode="after")
    def validate_route(self):
        if self.dispense_id:
            if self.event_id != f"{self.dispense_id}:dispense" or self.order_id or self.destination_id:
                raise ValueError("Invalid dispensing reservation")
        elif (
            self.event_id != f"{self.source_id}:transfer"
            or not self.order_id
            or not self.destination_id
            or self.location_id == self.destination_id
        ):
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
        if getattr(move, "return_order_id", None):
            payload["return_order_id"] = str(move.return_order_id)
    return payload


def pending_credits(stock):
    # CARE records usable returns and issue reversals in net_content immediately.
    # Odoo's free quantity excludes those credits until the worker posts them.
    return StockMove.objects.filter(stock=stock, sent_at=None, action__in=[Action.RETURN, Action.CANCEL]).aggregate(
        total=Sum("quantity", default=0)
    )["total"]


def _confirm(move, *, handover=False):
    credits = pending_credits(move.stock)
    try:
        response = OdooConnector.call_api("api/care/inventory/reserve", movement_payload(move))
        ack = Confirmation.model_validate(response)
        if ack.event_id != move.event_id:
            raise OdooError("Odoo confirmed a different reservation")
        if handover and ack.move_id != move.reserved_move_id:
            raise OdooError("Odoo confirmed a different stock move")
    except (OdooError, ValidationError) as exc:
        # The upstream rejection and validation input may contain internal data.
        # Log a correlation ID, never the response body or its error message.
        logger.error(
            "Unconfirmed Odoo stock reservation %s (%s, HTTP %s)",
            move.event_id,
            type(exc).__name__,
            getattr(exc, "http_status", None),
        )
        if handover:
            raise CareValidationError(
                "Could not confirm the stock reservation. Do not hand over this batch. Check with the inventory team"
            ) from exc
        raise CareValidationError(
            "Could not reserve this batch. Refresh the stock balance and check the order before retrying"
        ) from exc
    # Cap spendable stock at the latest Odoo balance. Preserve any local pending
    # credits, which check_available will exclude until their acknowledgements.
    item = move.stock.item
    remaining = item.net_content if handover else item.net_content - move.quantity
    net = min(remaining, int(ack.available) + credits)
    if net != item.net_content:
        InventoryItem.objects.filter(pk=item.pk).update(net_content=net, modified_date=timezone.now())
    return ack


def reserve_dispense(stock, dispense):
    """CARE holds the inventory row until the patient transaction commits or rolls back."""
    if dispense.quantity <= 0 or dispense.quantity != int(dispense.quantity):
        raise CareValidationError("Use a positive whole number of dispensing units")
    if StockMove.objects.filter(
        Q(stock=stock, action=Action.CANCEL_RETURN)
        | Q(destination=stock, action=Action.CANCEL_TRANSFER)
        | Q(stock=stock, action=Action.DISPENSE, reserved_move_id=None),
        sent_at=None,
    ).exists():
        raise CareValidationError("Wait for confirmation of earlier withdrawals before dispensing this batch")
    completed = dispense.status == "completed"
    move = StockMove(
        stock=stock,
        source_id=dispense.external_id,
        dispense_id=dispense.external_id,
        action=Action.DISPENSE if completed else Action.HOLD_DISPENSE,
        quantity=dispense.quantity,
    )
    ack = _confirm(move)
    move.reserved_move_id = ack.move_id
    if not completed:
        move.sent_at = timezone.now()
    move.save()
    OdooStock.objects.filter(pk=stock.pk).update(revision=F("revision") + 1)
    if completed:
        transaction.on_commit(partial(send_stock_moves.delay, stock.pk), robust=True)


def finish_dispense(stock, dispense, *, cancel):
    """Recheck the assigned lot synchronously at handover. Release only after CARE commits."""
    hold = StockMove.objects.filter(
        stock=stock,
        source_id=dispense.external_id,
        dispense_id=dispense.external_id,
        action=Action.HOLD_DISPENSE,
        quantity=dispense.quantity,
    ).first()
    if not hold:
        raise CareValidationError("No matching dispensing reservation. Ask the inventory team to check this order")
    if not cancel:
        hold.stock = stock
        _confirm(hold, handover=True)
    hold.action = Action.RELEASE_DISPENSE if cancel else Action.DISPENSE
    hold.sent_at = None
    hold.save(update_fields=["action", "sent_at"])
    OdooStock.objects.filter(pk=stock.pk).update(revision=F("revision") + 1)
    transaction.on_commit(partial(send_stock_moves.delay, stock.pk), robust=True)


def reserve(stock, target, delivery):
    """The caller holds both inventory rows until the CARE delivery commits or rolls back."""
    # Do not let a synchronous reservation overtake an outstanding issue or reversal.
    if StockMove.objects.filter(
        Q(stock=stock, action__in=[Action.DISPENSE, Action.CANCEL_RETURN, Action.TRANSFER])
        | Q(destination=stock, action=Action.CANCEL_TRANSFER),
        sent_at=None,
    ).exists():
        raise CareValidationError("Wait for confirmation of earlier withdrawals before dispatching this batch")
    destination, created = OdooStock.objects.get_or_create(item=target)
    if target.status != "active" or (created and target.net_content):
        raise CareValidationError("Ask the receiving store to check its stock balance before dispatching this batch")
    move = StockMove(
        stock=stock,
        destination=destination,
        source_id=delivery.external_id,
        order_id=delivery.order.external_id,
        action=Action.RESERVE,
        quantity=delivery.supplied_item_quantity,
    )
    ack = _confirm(move)
    move.reserved_move_id = ack.move_id
    move.sent_at = timezone.now()
    move.save()
    OdooStock.objects.filter(pk__in=[stock.pk, target.pk]).update(revision=F("revision") + 1)


def check_reservations(reservations, managed, revisions):
    """Called under inventory row locks. Reject missing or altered holds, even after a stale HTTP response."""
    remote = {r.event_id: r for r in reservations}
    if len(remote) != len(reservations) or len({r.move_id for r in reservations}) != len(remote):
        raise OdooError("Duplicate Odoo reservation")
    deliveries = dict(
        SupplyDelivery.objects.filter(
            status="in_progress",
            supplied_inventory_item_id__in=managed,
            order__origin_id=F("supplied_inventory_item__location_id"),
            order__origin__odoostore__isnull=False,
            order__destination__odoostore__isnull=False,
        ).values_list("external_id", "supplied_inventory_item_id")
    )
    preparations = dict(
        MedicationDispense.objects.filter(
            status__in=["preparation", "in_progress", "on_hold"], item_id__in=managed
        ).values_list("external_id", "item_id")
    )
    invalid = set()
    holds = StockMove.objects.filter(action__in=[Action.RESERVE, Action.HOLD_DISPENSE]).select_related(
        "stock__item__location__facility", "stock__item__product", "destination__item__location"
    )
    for hold in holds:
        documents = deliveries if hold.destination_id else preparations
        source = documents.pop(hold.source_id, None)
        actual = remote.pop(hold.event_id, None)
        expected = Reservation(**movement_payload(hold), move_id=hold.reserved_move_id)
        if source != hold.stock_id or actual != expected:
            invalid.add(hold.stock_id)
    invalid.update(deliveries.values())
    invalid.update(preparations.values())
    invalid = {pk for pk in invalid if managed[pk] == revisions.get(pk)}
    if invalid:
        logger.error("Missing or inconsistent Odoo reservations on %d stock items", len(invalid))
    return invalid, remote


def recover_orphans(remote, managed, revisions):
    """An HTTP timeout or later CARE rollback can leave Odoo assigned with no CARE record.

    The writer locks the source before sending. The snapshot has now locked the same row, so a
    fresh read can distinguish rollback from an uncommitted issue. Never release a reservation
    for a known document, including a receipt or cancellation whose acknowledgement is in flight.
    """
    if not remote:
        return
    ids = {r.source_id for r in remote.values()}
    known = set(SupplyDelivery._base_manager.filter(external_id__in=ids).values_list("external_id", flat=True))
    known.update(MedicationDispense._base_manager.filter(external_id__in=ids).values_list("external_id", flat=True))
    known.update(StockMove.objects.filter(source_id__in=ids).values_list("source_id", flat=True))
    missing = [hold for hold in remote.values() if hold.source_id not in known]
    if not missing:
        return
    # Legacy explicit mappings can have no OdooStore. Match all three source IDs.
    stocks = {
        (facility, location, product): pk
        for pk, facility, location, product in OdooStock.objects.filter(
            item__product__external_id__in=[r.product_id for r in missing]
        ).values_list(
            "pk", "item__location__facility__external_id", "item__location__external_id", "item__product__external_id"
        )
    }
    for hold in missing:
        source = stocks.get((hold.facility_id, hold.location_id, hold.product_id))
        target = stocks.get((hold.facility_id, hold.destination_id, hold.product_id))
        if not source or source not in revisions or managed.get(source) != revisions[source]:
            continue
        if not hold.dispense_id and not target:
            continue
        StockMove.objects.create(
            stock_id=source,
            destination_id=target,
            source_id=hold.source_id,
            order_id=hold.order_id,
            dispense_id=hold.dispense_id,
            action=Action.RELEASE_DISPENSE if hold.dispense_id else Action.RELEASE,
            reserved_move_id=hold.move_id,
            quantity=hold.quantity,
        )
        transaction.on_commit(partial(send_stock_moves.delay, source), robust=True)
        logger.warning("Queued release of an Odoo reservation without a committed CARE record")
