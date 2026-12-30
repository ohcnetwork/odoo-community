"""Read-only location policy and queue state for CARE's pharmacy screens."""

from datetime import timedelta
from uuid import UUID

from care.emr.models.location import FacilityLocation
from care.emr.models.supply_delivery import SupplyDelivery
from care.security.authorization import AuthorizationController
from django.db.models import F, Min, Q
from django.utils import timezone
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.generics import get_object_or_404
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from care_odoo_community.models import OdooStock, OdooStore, StockMove
from care_odoo_community.settings import plugin_settings


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def inventory_status(request):
    try:
        location_id = UUID(request.query_params.get("location_id", ""))
    except ValueError as exc:
        raise ValidationError("Supply a valid CARE location ID") from exc
    store = get_object_or_404(FacilityLocation, external_id=location_id, facility__deleted=False)

    def can(action):
        return AuthorizationController.call(action, request.user, store)

    supply = can("can_list_facility_supply_delivery") or can("can_write_facility_supply_delivery")
    if not supply and not any(
        can(action)
        for action in (
            "can_list_location_inventory_item",
            "can_list_location_medication_dispense",
            "can_write_location_medication_dispense",
            "can_write_facility_external_supply_delivery",
        )
    ):
        raise PermissionDenied("Inventory access is required at this location")
    stocks = OdooStock.objects.filter(item__location=store)
    active = plugin_settings.CARE_ODOO_INVENTORY_SYNC and (
        OdooStore.objects.filter(pk=store.pk).exists() or stocks.exists()
    )
    pending = failed = 0
    pending_orders = set()
    blocked_orders = set()
    synced = None
    stale = False
    if active:
        synced = stocks.aggregate(synced=Min("synced_at"))["synced"]
        cutoff = timezone.now() - timedelta(seconds=plugin_settings.CARE_ODOO_STOCK_MAX_AGE_SECONDS)
        stale = (
            bool(synced and synced < cutoff)
            or StockMove.objects.filter(
                stock__item__location=store,
                stock__synced_at=None,
                action__in=[StockMove.Action.HOLD_DISPENSE, StockMove.Action.RESERVE],
            ).exists()
        )
        # A posted receipt has not credited CARE until a snapshot requested
        # after its acknowledgement has refreshed the receiving balance.
        waiting = StockMove.objects.filter(
            Q(stock__item__location=store) | Q(destination__item__location=store)
        ).filter(
            Q(sent_at=None)
            | (
                Q(action=StockMove.Action.TRANSFER)
                & (Q(destination__synced_at=None) | Q(destination__synced_at__lt=F("sent_at")))
            )
            | (
                Q(
                    action__in=[
                        StockMove.Action.RELEASE,
                        StockMove.Action.CANCEL_TRANSFER,
                        StockMove.Action.RELEASE_DISPENSE,
                    ]
                )
                & (Q(stock__synced_at=None) | Q(stock__synced_at__lt=F("sent_at")))
            )
        )
        for order_id, failed_at in waiting.values_list("order_id", "failed_at"):
            pending += 1
            failed += int(failed_at is not None)
            if supply and order_id:
                pending_orders.add(order_id)
        if supply and plugin_settings.CARE_ODOO_SEPARATE_TRANSFER_STAFF:
            blocked_orders = set(
                SupplyDelivery.objects.filter(
                    order__destination=store,
                    order__origin__isnull=False,
                    created_by=request.user,
                    order__supplydelivery__status="in_progress",
                    order__supplydelivery__deleted=False,
                ).values_list("order__external_id", flat=True)
            )
    return Response(
        {
            "active": active,
            "synced_at": synced,
            "stale": stale,
            "pending": pending,
            "failed": failed,
            "pending_order_ids": sorted(pending_orders),
            "blocked_receipt_order_ids": sorted(blocked_orders),
            "separate_transfer_staff": active and plugin_settings.CARE_ODOO_SEPARATE_TRANSFER_STAFF,
            "require_prescription": active and plugin_settings.CARE_ODOO_REQUIRE_PRESCRIPTION,
            "nonprescription_knowledge_ids": [
                str(UUID(value.strip()))
                for value in plugin_settings.CARE_ODOO_NONPRESCRIPTION_KNOWLEDGE_IDS.split(",")
                if active and value.strip()
            ],
        },
        headers={"Cache-Control": "private, no-store"},
    )
