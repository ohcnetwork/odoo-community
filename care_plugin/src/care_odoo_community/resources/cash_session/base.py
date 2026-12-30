from functools import cached_property
from uuid import UUID

from care.emr.api.viewsets.base import EMRBaseViewSet
from care.emr.models import FacilityLocation
from care.facility.models import Facility
from care.security.authorization import AuthorizationController
from care.utils.shortcuts import get_object_or_404
from pydantic import ValidationError as SchemaError
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from care_odoo_community.settings import plugin_settings


def cash_record(model, payload):
    # The EMR exception handler would include the original response in schema errors.
    try:
        return model.model_validate(payload).model_dump(mode="json")
    except SchemaError:
        raise ValidationError("Could not confirm the cash record. Check the session before retrying") from None


class CashViewSet(EMRBaseViewSet):
    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        # Check facility access before parsing any cashier or transfer data.
        _ = self.facility

    @cached_property
    def facility(self):
        if not plugin_settings.CARE_ODOO_CASH_SESSIONS:
            raise NotFound()
        facility = get_object_or_404(Facility, external_id=self.kwargs["facility_external_id"])
        if not AuthorizationController.call(
            "can_write_payment_reconciliation_in_facility", self.request.user, facility
        ):
            raise PermissionDenied("Cash management requires payment access")
        return facility

    def locations(self):
        return AuthorizationController.call(
            "get_accessible_facility_locations",
            FacilityLocation.objects.filter(facility=self.facility),
            self.request.user,
            self.facility,
        )

    def location_id(self, value):
        try:
            location_id = UUID(str(value))
        except ValueError as exc:
            raise ValidationError("Invalid counter ID") from exc
        return str(get_object_or_404(self.locations(), external_id=location_id).external_id)

    def scope(self):
        return {
            "facility_external_id": str(self.facility.external_id),
            "external_user_id": str(self.request.user.external_id),
        }
