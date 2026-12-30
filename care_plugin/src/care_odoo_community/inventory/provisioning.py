"""Provision CARE stores and materialize received lots inside the stock snapshot transaction."""

import logging
from itertools import batched

from care.emr.models.inventory_item import InventoryItem
from care.emr.models.location import FacilityLocation
from care.emr.models.product import Product
from care.emr.models.product_knowledge import ProductKnowledge
from care.emr.models.supply_delivery import DeliveryOrder
from care.emr.models.supply_request import RequestOrder
from django.db import transaction
from django.db.models import Q

from care_odoo_community.connector.connector import OdooConnector, OdooError
from care_odoo_community.models import KnowledgeEntry, OdooStore

logger = logging.getLogger(__name__)


def _native_locations(location_ids):
    # Never turn an operational, native CARE store into an Odoo shelf as a side effect of installing the plug.
    occupied = set(
        InventoryItem.objects.filter(location_id__in=location_ids, odoostock__isnull=True)
        .exclude(net_content=0)
        .values_list("location_id", flat=True)
    )
    for model in (DeliveryOrder, RequestOrder):
        nonfinal = model.objects.filter(Q(origin_id__in=location_ids) | Q(destination_id__in=location_ids)).exclude(
            status__in=["completed", "abandoned", "entered_in_error"]
        )
        for origin, destination in nonfinal.values_list("origin_id", "destination_id"):
            occupied.update([origin, destination])
    return occupied


def _stores():
    return FacilityLocation.objects.filter(
        status="active", inventory_usage="store", facility__deleted=False, odoostore__isnull=True
    )


def sync_stores():
    """Only send new eligible locations. Odoo reuses an existing binding by UUID on retry."""
    connected = skipped = 0
    for group in batched(
        _stores().select_related("facility").order_by("pk").iterator(chunk_size=100), 100, strict=False
    ):
        busy = _native_locations([loc.pk for loc in group])
        entries = {
            str(loc.external_id): {
                "location_id": str(loc.external_id),
                "facility_id": str(loc.facility.external_id),
                "name": f"{loc.facility.name[:200]} · {loc.name}",
            }
            for loc in group
            if loc.pk not in busy
        }
        skipped += len(group) - len(entries)
        if not entries:
            continue
        response = OdooConnector.call_api("api/care/inventory/stores", {"items": list(entries.values())})
        results = response.get("items")
        if not isinstance(results, list) or len(results) != len(entries):
            raise OdooError("Odoo did not acknowledge the requested stores")
        bindings = {}
        for expected, result in zip(entries, results, strict=True):
            if not isinstance(result, dict) or result.get("location_id") != expected:
                raise OdooError("Unexpected Odoo dispensing store")
            shelf = result.get("odoo_location_id")
            if type(shelf) is not int or shelf < 1 or shelf in bindings.values():
                raise OdooError("Invalid Odoo shelf")
            bindings[expected] = shelf
        with transaction.atomic():
            locked = list(
                _stores()
                .filter(external_id__in=entries)
                .select_related("facility")
                .select_for_update(of=("self",))
                .order_by("pk")
            )
            occupied = _native_locations([loc.pk for loc in locked])
            for loc in locked:
                key = str(loc.external_id)
                if loc.pk in occupied or entries[key]["facility_id"] != str(loc.facility.external_id):
                    raise OdooError("Store changed during onboarding. Reconcile it before retrying")
                OdooStore.objects.create(location=loc, odoo_location_id=bindings[key])
                connected += 1
    if skipped:
        logger.warning("Left %d CARE stores with native balances or open orders unchanged", skipped)
    return {"connected": connected, "skipped": skipped}


def receive_products(lines, locations, products):
    """Only create products for a known store, acknowledged stock variant and exact CARE unit."""
    automatic = [line for line in lines if line.knowledge_id]
    if not automatic:
        return set()
    stores = dict(
        OdooStore.objects.filter(location_id__in=[loc.pk for loc in locations.values()]).values_list(
            "location_id", "odoo_location_id"
        )
    )
    ids = {line.knowledge_id for line in automatic}
    knowledge = ProductKnowledge._base_manager.select_for_update().order_by("pk").in_bulk(ids, field_name="external_id")
    acknowledged = dict(KnowledgeEntry.objects.filter(source_id__in=ids).values_list("source_id", "odoo_id"))
    unavailable, create = set(), {}
    for line in automatic:
        source = knowledge.get(line.knowledge_id)
        location = locations.get(line.location_id)
        if not (
            source
            and location
            and line.lot_number
            and line.lot_number.strip()
            and line.odoo_location_id
            and line.odoo_location_id == stores.get(location.pk)
            and line.odoo_product_id
            and line.odoo_product_id == acknowledged.get(line.knowledge_id)
            and location.facility.external_id == line.facility_id
            and source.facility_id in (None, location.facility_id)
        ):
            raise OdooError(f"Unverified CARE store, Product Knowledge or lot for {line.product_id}")
        unit = source.base_unit or {}
        if not (
            isinstance(unit, dict)
            and line.unit_system
            and line.unit_code
            and str(unit.get("system") or "").strip() == line.unit_system
            and str(unit.get("code") or "").strip() == line.unit_code
        ):
            raise OdooError(f"Dispensing unit mismatch for {line.knowledge_id}")
        if source.deleted or source.status != "active" or not line.expiration_date:
            unavailable.add(line.product_id)
        product = products.get(line.product_id)
        if product:
            if product.product_knowledge_id != source.pk or product.product_type != source.product_type:
                raise OdooError(f"Unexpected Product Knowledge for {line.product_id}")
            continue
        product = Product(
            external_id=line.product_id,
            facility_id=location.facility_id,
            status="active",
            product_knowledge=source,
            product_type=source.product_type,
            batch={"lot_number": line.lot_number},
            expiration_date=line.expiration_date,
        )
        products[line.product_id] = create[line.product_id] = product

    if not create:
        return unavailable
    # Serialize by knowledge above. Never adopt a matching lot by its label alone.
    existing = set(
        Product._base_manager.filter(
            product_knowledge_id__in=[p.product_knowledge_id for p in create.values()],
            facility_id__in=[p.facility_id for p in create.values()],
            batch__lot_number__in=[p.batch["lot_number"] for p in create.values()],
        ).values_list("facility_id", "product_knowledge_id", "batch__lot_number")
    )
    for product in create.values():
        key = (product.facility_id, product.product_knowledge_id, product.batch["lot_number"])
        if key in existing:
            raise OdooError("A different CARE product already uses this batch. Reconcile existing stock first")
        existing.add(key)
    # This is the trusted creation path. Regular Product.save() is guarded by the plug.
    Product.objects.bulk_create(create.values())
    return unavailable
