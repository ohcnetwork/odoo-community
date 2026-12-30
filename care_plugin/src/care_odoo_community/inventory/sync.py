"""Exchange complete dispensing stock snapshots and committed CARE stock movements."""

import logging
from decimal import Decimal
from uuid import UUID

from care.emr.models.inventory_item import InventoryItem
from care.emr.models.location import FacilityLocation
from care.emr.models.product import Product
from care.emr.models.supply_delivery import SupplyDelivery
from django.db import transaction
from django.db.models import Case, Exists, F, OuterRef, Q, Subquery, When
from django.utils import timezone
from pydantic import AwareDatetime, BaseModel, Field, ValidationError

from care_odoo_community.connector.connector import OdooConnectionError, OdooConnector, OdooError
from care_odoo_community.inventory.knowledge import sync_knowledge
from care_odoo_community.inventory.provisioning import receive_products, sync_stores
from care_odoo_community.inventory.reservations import (
    Reservation,
    check_reservations,
    movement_payload,
    recover_orphans,
)
from care_odoo_community.models import OdooStock, StockMove

logger = logging.getLogger(__name__)


class StockLine(BaseModel):
    facility_id: UUID
    location_id: UUID
    product_id: UUID
    quantity: Decimal = Field(ge=0, max_digits=20, decimal_places=6)
    lot_number: str | None
    expiration_date: AwareDatetime | None
    removal_date: AwareDatetime | None = None
    knowledge_id: UUID | None = None
    odoo_product_id: int | None = Field(default=None, gt=0, strict=True)
    odoo_location_id: int | None = Field(default=None, gt=0, strict=True)
    unit_system: str | None = None
    unit_code: str | None = None


class Snapshot(BaseModel):
    items: list[StockLine]
    reservations: list[Reservation] = Field(default_factory=list)


def flush_moves(stock_id=None, *, refresh_transfers=False):
    """A failed move blocks later moves of that item. Concurrent retries use the same Odoo event ID."""
    moves = StockMove.objects.filter(sent_at=None)
    if stock_id is not None:
        # A transfer touches two balances. Preserve event ordering on both even when a
        # post-commit task wakes up for just one side.
        moves = moves.filter(Q(stock_id=stock_id) | Exists(moves.filter(destination__isnull=False)))
    # A return can span multiple dispenses. Resolve its order once per allocation in the
    # existing outbox query. Never send patient identifiers or guess a URL from a line ID.
    order = SupplyDelivery.objects.filter(
        external_id=OuterRef("source_id"),
        supplied_inventory_item_id=OuterRef("stock_id"),
        order__destination_id=OuterRef("stock__item__location_id"),
        order__patient__isnull=False,
    ).values("order__external_id")
    moves = (
        moves.select_related("stock__item__location__facility", "stock__item__product", "destination__item__location")
        .annotate(
            return_order_id=Case(
                When(action__in=(StockMove.Action.RETURN, StockMove.Action.CANCEL_RETURN), then=Subquery(order))
            )
        )
        .order_by("id")
    )
    blocked = set()
    sent = 0
    refresh = False
    for move in moves.iterator(chunk_size=100):
        affected = {move.stock_id}
        if move.destination_id:
            affected.add(move.destination_id)
        if affected & blocked:
            blocked.update(affected)
            continue
        release = move.action in (StockMove.Action.RELEASE, StockMove.Action.RELEASE_DISPENSE)
        endpoint = "api/care/inventory/release" if release else "api/care/inventory/move"
        try:
            response = OdooConnector.call_api(endpoint, movement_payload(move))
            if (
                not isinstance(response, dict)
                or response.get("event_id") != move.event_id
                or (
                    move.reserved_move_id
                    and (type(response.get("move_id")) is not int or response["move_id"] != move.reserved_move_id)
                )
                or (release and response.get("state") != "cancel")
                or (
                    move.action == StockMove.Action.DISPENSE
                    and move.reserved_move_id
                    and response.get("state") != "done"
                )
            ):
                raise OdooError("Invalid stock movement acknowledgement")
        except OdooError as exc:
            StockMove.objects.filter(pk=move.pk, sent_at=None).update(failed_at=timezone.now())
            logger.error("Odoo stock movement %s remains pending", move.pk)
            if isinstance(exc, OdooConnectionError):
                raise
            blocked.update(affected)
            continue
        acknowledged = StockMove.objects.filter(pk=move.pk, sent_at=None).update(sent_at=timezone.now(), failed_at=None)
        sent += acknowledged
        if acknowledged and (move.destination_id or release):
            refresh = True
    # One snapshot per drained batch, including all lines of a ward receipt.
    # A failed refresh leaves the movement acknowledged and Beat can refresh later.
    if refresh_transfers and refresh:
        _refresh_balances()
    return sent


def _resolve_stock(lines):
    locations = (
        FacilityLocation.objects.filter(status="active", inventory_usage="store", facility__deleted=False)
        .select_related("facility")
        .in_bulk({line.location_id for line in lines}, field_name="external_id")
    )
    products = Product.objects.in_bulk({line.product_id for line in lines}, field_name="external_id")
    unavailable = receive_products(lines, locations, products)
    quantities = {}
    expirations = {}
    removals = {}
    imported = {line.product_id for line in lines if line.knowledge_id}
    now = timezone.now()
    for line in lines:
        location = locations.get(line.location_id)
        product = products.get(line.product_id)
        if not (
            location
            and product
            and location.facility.external_id == line.facility_id
            and product.facility_id == location.facility_id
        ):
            raise OdooError(f"Invalid CARE store or product mapping at {line.location_id} for {line.product_id}")
        key = (location.pk, product.pk)
        if key in quantities:
            raise OdooError(f"Duplicate stock mapping at {line.location_id} for {line.product_id}")
        if ((product.batch or {}).get("lot_number") or None) != line.lot_number:
            raise OdooError(f"Lot number does not match CARE product {line.product_id}")
        if expirations.setdefault(product.pk, line.expiration_date) != line.expiration_date:
            raise OdooError(f"Conflicting batch expiry for CARE product {line.product_id}")
        if removals.setdefault(product.pk, line.removal_date) != line.removal_date:
            raise OdooError(f"Conflicting batch removal dates for CARE product {line.product_id}")
        expiry = line.expiration_date or product.expiration_date
        # CARE dispenses whole units. A partial unit must never be rounded up.
        available = (
            product.status == "active"
            and product.external_id not in unavailable
            and (not expiry or expiry > now)
            and (not line.removal_date or line.removal_date > now)
        )
        quantities[key] = int(line.quantity) if available else 0

    expiry_updates = {}
    for product in products.values():
        expiry = expirations[product.pk]
        if (expiry or product.external_id in imported) and product.expiration_date != expiry:
            product.expiration_date = expiry
            product.modified_date = now
            expiry_updates[product.pk] = product
    return quantities, expiry_updates, removals


@transaction.atomic
def _apply_snapshot(snapshot, revisions, requested_at):
    quantities, expiry_updates, removals = _resolve_stock(snapshot.items)
    locations = {location_id for location_id, product_id in quantities}
    items = InventoryItem.objects.filter(Q(location_id__in=locations) | Q(odoostock__isnull=False))
    existing = set(items.values_list("location_id", "product_id"))
    InventoryItem.objects.bulk_create(
        [
            InventoryItem(location_id=loc, product_id=product, status="active")
            for loc, product in quantities.keys() - existing
        ],
        ignore_conflicts=True,
    )

    # Lock in the same order as CARE's lock_inventory_items. No network I/O under these locks.
    locked = list(items.select_for_update(of=("self",)).order_by("pk"))
    stocks = OdooStock.objects.in_bulk()
    managed = {pk: stock.revision for pk, stock in stocks.items()}
    # Quantities are already net of all reservations, including CARE's own transfers.
    invalid, unmatched = check_reservations(snapshot.reservations, managed, revisions)
    refresh, new, retired, changed, revised_dates = [], [], [], [], []
    for item in locked:
        key = (item.location_id, item.product_id)
        if item.pk in managed:
            if managed[item.pk] != revisions.get(item.pk):
                expiry_updates.pop(item.product_id, None)
                continue
            if key in quantities and item.pk not in invalid:
                refresh.append(item.pk)
                stock = stocks[item.pk]
                if stock.removal_date != removals[item.product_id]:
                    stock.removal_date = removals[item.product_id]
                    revised_dates.append(stock)
            else:
                retired.append(item.pk)
        else:
            if item.net_content != 0:
                raise OdooError("Reconcile native stock before connecting this store to Odoo")
            if key not in quantities:
                continue
            new.append(OdooStock(item=item, synced_at=requested_at, removal_date=removals[item.product_id]))

        quantity = quantities.get(key, 0) if item.status == "active" and item.pk not in invalid else 0
        if item.net_content != quantity:
            item.net_content = quantity
            item.modified_date = timezone.now()
            changed.append(item)

    Product.objects.bulk_update(expiry_updates.values(), ["expiration_date", "modified_date"])
    OdooStock.objects.bulk_create(new)
    OdooStock.objects.bulk_update(revised_dates, ["removal_date"], batch_size=500)
    recover_orphans(unmatched, managed, revisions)
    OdooStock.objects.filter(pk__in=refresh).update(synced_at=requested_at, revision=F("revision") + 1)
    OdooStock.objects.filter(pk__in=retired).update(synced_at=None, revision=F("revision") + 1)
    InventoryItem.objects.bulk_update(changed, ["net_content", "modified_date"], batch_size=500)
    return len(refresh) + len(new)


def _refresh_balances():
    # Exclude unacknowledged moves before fetching. A dispense or newer snapshot during the
    # request will increment the item's revision, keeping this response from restoring stale stock.
    pending = StockMove.objects.filter(sent_at=None)
    targets = pending.exclude(destination_id=None).values("destination_id")
    revisions = dict(
        OdooStock.objects.exclude(pk__in=pending.values("stock_id"))
        .exclude(pk__in=targets)
        .values_list("pk", "revision")
    )
    requested_at = timezone.now()
    response = OdooConnector.call_api("api/care/inventory/snapshot", {})
    try:
        snapshot = Snapshot.model_validate(response)
    except ValidationError as exc:
        raise OdooError("Invalid stock snapshot from Odoo") from exc
    return _apply_snapshot(snapshot, revisions, requested_at)


def reconcile():
    sent = flush_moves()
    refreshed = _refresh_balances()
    return {"sent": sent, "refreshed": refreshed, "pending": StockMove.objects.filter(sent_at=None).count()}


def sync_inventory():
    """One scheduled pass. Stock recovery must still run if catalogue setup has failed."""
    errors = []
    status = {}
    for key, operation in (("stores", sync_stores), ("knowledge", sync_knowledge)):
        try:
            status[key] = operation()
        except OdooError as exc:
            logger.error("Odoo %s sync failed", key)
            errors.append(str(exc))
    result = reconcile()
    if errors:
        raise OdooError(" ".join(errors))
    return {**result, **status}
