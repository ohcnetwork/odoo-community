from urllib.parse import urlencode

from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from care_odoo_community.connector.connector import OdooConnector
from care_odoo_community.models import BillingEvent
from care_odoo_community.resources.cash_session.base import CashViewSet
from care_odoo_community.resources.cash_session.spec import (
    CloseSessionRequest,
    CounterData,
    OpenSessionRequest,
    SessionData,
)


class CashSessionViewSet(CashViewSet):
    def _session(self, endpoint, data, method="POST", status=200):
        response = OdooConnector.call_api("api/care/cash/session" + endpoint, data, method)
        session = response["session"]
        result = SessionData.model_validate(session).model_dump(mode="json") if session else None
        return Response({"success": True, "session": result}, status=status)

    def create(self, request, **kwargs):
        data = OpenSessionRequest.model_validate(request.data)
        return self._session(
            "",
            {
                **self.scope(),
                "external_user_name": request.user.full_name,
                "counter_x_care_id": self.location_id(data.counter_x_care_id),
                "opening_balance": str(data.opening_balance),
            },
            status=201,
        )

    @action(detail=False, methods=["put", "post"], url_path="close")
    def close_session(self, request, **kwargs):
        data = CloseSessionRequest.model_validate(request.data)
        counter = self.location_id(data.counter_x_care_id)
        if BillingEvent.objects.filter(sent_at=None, payload__counter_data__x_care_id=counter).exists():
            raise ValidationError("Retry pending cash payments before closing this counter")
        return self._session(
            "/close",
            {
                **self.scope(),
                "counter_x_care_id": counter,
                "closed_by_ext_id": str(request.user.external_id),
                "closed_by_name": request.user.full_name,
            },
            "PUT",
        )

    @action(detail=False, methods=["post"], url_path="current")
    def current_session(self, request, **kwargs):
        return self._session(
            "/current",
            {
                **self.scope(),
                "counter_x_care_id": self.location_id(request.data.get("counter_x_care_id")),
            },
        )

    def list(self, request, **kwargs):
        params = self.scope()
        if status := request.query_params.get("status"):
            params["status"] = status
        response = OdooConnector.call_api("api/care/cash/session/list?" + urlencode(params), {}, "GET")
        sessions = [SessionData.model_validate(s).model_dump(mode="json") for s in response["sessions"]]
        return Response({"success": True, "sessions": sessions})

    @action(detail=False, methods=["get"], url_path="counters")
    def list_counters(self, request, **kwargs):
        params = urlencode({"facility_external_id": str(self.facility.external_id)})
        response = OdooConnector.call_api("api/care/cash/counters?" + params, {}, "GET")
        allowed = {str(pk) for pk in self.locations().values_list("external_id", flat=True)}
        counters = [
            CounterData.model_validate(c).model_dump(mode="json")
            for c in response["counters"]
            if c.get("x_care_id") in allowed
        ]
        return Response({"success": True, "counters": counters, "count": len(counters)})
