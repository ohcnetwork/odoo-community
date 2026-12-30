from django.http import JsonResponse
from django.urls import include, path
from rest_framework.routers import DefaultRouter

from care_odoo_community.inventory.status import inventory_status
from care_odoo_community.resources.cash_session.viewset import CashSessionViewSet
from care_odoo_community.resources.cash_transfer.viewset import CashTransferViewSet
from care_odoo_community.resources.employee.viewset import EmployeeViewSet


def ping(request):
    return JsonResponse({"status": "OK"})


router = DefaultRouter()
router.register("employee", EmployeeViewSet, basename="employee")

# Facility-scoped router for cash management
facility_router = DefaultRouter()
facility_router.register("cash-session", CashSessionViewSet, basename="cash-session")
facility_router.register("cash-transfer", CashTransferViewSet, basename="cash-transfer")

urlpatterns = [
    path("ping/", ping, name="ping"),
    path("inventory/status/", inventory_status, name="odoo-inventory-status"),
    path("", include(router.urls)),
    path(
        "facility/<uuid:facility_external_id>/",
        include(facility_router.urls),
    ),
]
