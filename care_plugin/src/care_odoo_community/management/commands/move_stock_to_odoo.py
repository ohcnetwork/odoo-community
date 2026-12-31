"""Hand the stock that CARE already holds over to Odoo, so sync_odoo_inventory can connect those stores.

export prints what Odoo needs. Load it there, then run finish. Nobody may use CARE in between.
"""

import json
from decimal import Decimal

from care.emr.models.inventory_item import InventoryItem
from care.emr.models.location import FacilityLocation
from care.emr.models.medication_dispense import MedicationDispense
from care.emr.models.product import Product
from care.emr.models.supply_delivery import DeliveryOrder, SupplyDelivery
from care.emr.models.supply_request import RequestOrder, SupplyRequest
from care.emr.resources.charge_item.handle_charge_item_cancel import handle_charge_item_cancel
from care.emr.resources.charge_item.spec import ChargeItemStatusOptions
from care.emr.resources.medication.request.spec import MedicationRequestDispenseStatus
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from care_odoo_community.inventory.knowledge import sync_knowledge
from care_odoo_community.inventory.sync import sync_inventory
from care_odoo_community.models import KnowledgeEntry, OdooStore
from care_odoo_community.settings import plugin_settings

FINAL = ("completed", "abandoned", "entered_in_error")


def _stores():
    return FacilityLocation.objects.filter(
        status="active", inventory_usage="store", facility__deleted=False, odoostore__isnull=True
    ).select_related("facility")


def _items(stores):
    return (
        InventoryItem.objects.filter(location__in=stores)
        .select_related("location__facility", "product__product_knowledge")
        .order_by("pk")
    )


def close_open_work(stores):
    """Odoo can't take over a half finished movement. Units on their way go back to the store that sent them."""
    now = timezone.now()
    counts = dict.fromkeys(("deliveries", "requests", "preparations", "preparations kept"), 0)
    involved = Q(origin__in=stores) | Q(destination__in=stores)
    for order in DeliveryOrder.objects.filter(involved).exclude(status__in=FINAL):
        moving = SupplyDelivery.objects.filter(order=order, status="in_progress").select_related(
            "supplied_inventory_item"
        )
        if order.origin_id:
            for line in moving:
                item = InventoryItem.objects.select_for_update().get(pk=line.supplied_inventory_item_id)
                item.net_content += line.supplied_item_quantity
                InventoryItem.objects.filter(pk=item.pk).update(net_content=item.net_content, modified_date=now)
        moving.update(status="abandoned", modified_date=now)
        done = SupplyDelivery.objects.filter(order=order, status="completed").exists()
        DeliveryOrder.objects.filter(pk=order.pk).update(status="completed" if done else "abandoned", modified_date=now)
        counts["deliveries"] += 1

    fulfilled = SupplyDelivery.objects.filter(supply_request__order=OuterRef("pk"), status="completed")
    for order in RequestOrder.objects.filter(involved).exclude(status__in=FINAL).annotate(done=Exists(fulfilled)):
        requests = SupplyRequest.objects.filter(order=order, status__in=("draft", "active", "suspended"))
        requests.update(status="completed" if order.done else "cancelled", modified_date=now)
        RequestOrder.objects.filter(pk=order.pk).update(
            status="completed" if order.done else "abandoned", modified_date=now
        )
        counts["requests"] += 1

    open_dispenses = MedicationDispense.objects.filter(
        item__location__in=stores, status__in=("preparation", "in_progress", "on_hold")
    ).select_related("charge_item", "authorizing_request")
    for dispense in open_dispenses:
        try:
            with transaction.atomic():
                if charge := dispense.charge_item:
                    handle_charge_item_cancel(charge)
                    charge.status = ChargeItemStatusOptions.aborted.value
                    charge.save()
                if request := dispense.authorizing_request:
                    # As when staff cancel it, so the medicine can be dispensed again
                    request.dispense_status = MedicationRequestDispenseStatus.incomplete.value
                    request.save(update_fields=["dispense_status", "modified_date"])
                MedicationDispense.objects.filter(pk=dispense.pk).update(
                    status="cancelled", authorizing_request=None, modified_date=now
                )
                item = InventoryItem.objects.select_for_update().get(pk=dispense.item_id)
                InventoryItem.objects.filter(pk=item.pk).update(
                    net_content=item.net_content + dispense.quantity, modified_date=now
                )
                counts["preparations"] += 1
        except ValidationError:
            # Already on an issued bill, so these units count as handed over
            MedicationDispense.objects.filter(pk=dispense.pk).update(status="completed", modified_date=now)
            counts["preparations kept"] += 1
    return counts


def name_lots(items):
    """Odoo needs one CARE product per facility, definition and lot number, and a number for every lot."""
    seen, renamed = {}, 0
    for product in Product.objects.filter(pk__in=items.values("product_id")).order_by("pk"):
        lot = str((product.batch or {}).get("lot_number") or "").strip()
        key = (product.facility_id, product.product_knowledge_id)
        if lot != (product.batch or {}).get("lot_number") or (*key, lot) in seen:
            lot = f"{lot or 'CARE'}-{str(product.external_id)[:8]}"
            Product.objects.filter(pk=product.pk).update(batch={**(product.batch or {}), "lot_number": lot})
            renamed += 1
        seen[(*key, lot)] = product.pk
    return renamed


def opening_stock(items):
    result = []
    for item in items:
        product = item.product
        quantity = int(max(item.net_content or Decimal(0), Decimal(0)))
        if product.status != "active" and not quantity:
            continue
        result.append(
            {
                "location_id": str(item.location.external_id),
                "facility_id": str(item.location.facility.external_id),
                "store": f"{item.location.facility.name[:200]} · {item.location.name}",
                "product_id": str(product.external_id),
                "knowledge_id": str(product.product_knowledge.external_id),
                "lot": product.batch["lot_number"],
                "expiry": product.expiration_date and product.expiration_date.isoformat(),
                "quantity": quantity,
            }
        )
    return result


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument("step", choices=("export", "finish"))

    def handle(self, step, **options):
        if not plugin_settings.CARE_ODOO_INVENTORY_SYNC:
            raise CommandError("Enable CARE_ODOO_INVENTORY_SYNC first")
        if step == "export":
            self.export()
        else:
            self.finish()

    def export(self):
        sync_knowledge()
        with transaction.atomic():
            stores = list(_stores())
            counts = close_open_work(stores)
            items = _items(stores)
            counts["lots renamed"] = name_lots(items)
            known = KnowledgeEntry.objects.filter(odoo_id__isnull=False).values("source_id")
            missing = items.exclude(net_content=0).exclude(product__product_knowledge__external_id__in=known)
            if names := sorted(
                {
                    getattr(item.product.product_knowledge, "name", f"product {item.product.external_id}")
                    for item in missing
                }
            ):
                raise CommandError(f"Odoo has no product for {', '.join(names)}. Give them a base unit in CARE")
            stock = opening_stock(items.filter(product__product_knowledge__external_id__in=known))
        self.stderr.write("Closed before the move: " + ", ".join(f"{value} {key}" for key, value in counts.items()))
        self.stdout.write(json.dumps(stock))

    def finish(self):
        # Odoo has these units now. The first sync below brings the same numbers back
        with transaction.atomic():
            items = _items(list(_stores()))
            before = {item.pk: item.net_content for item in items if item.net_content}
            InventoryItem.objects.filter(pk__in=before).update(net_content=0, modified_date=timezone.now())
        try:
            result = sync_inventory()
        finally:
            # A store that did not connect keeps its own balances, so the next run exports them again
            for item in InventoryItem.objects.filter(pk__in=before, location__odoostore__isnull=True):
                InventoryItem.objects.filter(pk=item.pk).update(net_content=before[item.pk])
        if result["stores"]["skipped"]:
            raise CommandError(f"{result['stores']['skipped']} stores are still not connected")
        after = dict(InventoryItem.objects.filter(pk__in=before).values_list("pk", "net_content"))
        changed = sum(after[pk] != quantity for pk, quantity in before.items())
        self.stdout.write(
            f"{OdooStore.objects.count()} stores connected. {len(before) - changed} balances are the same as before, "
            f"{changed} changed because the lot has expired or has no expiry date"
        )
