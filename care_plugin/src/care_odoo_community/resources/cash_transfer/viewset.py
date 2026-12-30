from urllib.parse import urlencode

from rest_framework.decorators import action
from rest_framework.response import Response

from care_odoo_community.connector.connector import OdooConnector
from care_odoo_community.resources.cash_session.base import CashViewSet
from care_odoo_community.resources.cash_transfer.spec import (
    AcceptTransferRequest,
    CancelTransferRequest,
    CreateTransferRequest,
    RejectTransferRequest,
    TransferData,
)


class CashTransferViewSet(CashViewSet):
    lookup_field = "external_id"
    lookup_value_regex = "[0-9]+"

    def _transfers(self, url, data, method):
        response = OdooConnector.call_api("api/care/cash/transfer/" + url, data, method)
        transfers = [TransferData.model_validate(t).model_dump(mode="json") for t in response["transfers"]]
        return Response({"success": True, "transfers": transfers})

    def list(self, request, **kwargs):
        params = self.scope()
        for field in ("status", "from_session_id", "to_session_id"):
            if value := request.query_params.get(field):
                params[field] = value
        if counter := request.query_params.get("counter_x_care_id"):
            params["counter_x_care_id"] = self.location_id(counter)
        return self._transfers("list?" + urlencode(params), {}, "GET")

    def create(self, request, **kwargs):
        data = CreateTransferRequest.model_validate(request.data).model_dump(mode="json")
        data.update(
            facility_external_id=str(self.facility.external_id),
            from_counter_x_care_id=self.location_id(data["from_counter_x_care_id"]),
            from_user_id=str(request.user.external_id),
            created_by_ext_id=str(request.user.external_id),
            created_by_name=request.user.full_name,
        )
        result = OdooConnector.call_api("api/care/cash/transfer", data)
        return Response(
            {"success": True, "transfer": TransferData.model_validate(result["transfer"]).model_dump(mode="json")},
            status=201,
        )

    def _resolve(self, transfer_id, operation, spec):
        data = spec.model_validate(self.request.data).model_dump(mode="json")
        actor = "cancelled" if operation == "cancel" else "resolved"
        data.update(
            {
                "facility_external_id": str(self.facility.external_id),
                "counter_x_care_id": self.location_id(data["counter_x_care_id"]),
                f"{actor}_by_ext_id": str(self.request.user.external_id),
                f"{actor}_by_name": self.request.user.full_name,
            }
        )
        response = OdooConnector.call_api(f"api/care/cash/transfer/{int(transfer_id)}/{operation}", data, "PUT")
        return Response(
            {"success": True, "transfer": TransferData.model_validate(response["transfer"]).model_dump(mode="json")}
        )

    @action(detail=True, methods=["put", "post"], url_path="accept")
    def accept_transfer(self, request, external_id, **kwargs):
        return self._resolve(external_id, "accept", AcceptTransferRequest)

    @action(detail=True, methods=["put", "post"], url_path="reject")
    def reject_transfer(self, request, external_id, **kwargs):
        return self._resolve(external_id, "reject", RejectTransferRequest)

    @action(detail=True, methods=["put", "post"], url_path="cancel")
    def cancel_transfer(self, request, external_id, **kwargs):
        return self._resolve(external_id, "cancel", CancelTransferRequest)

    @action(detail=False, methods=["get"], url_path="pending")
    def pending_transfers(self, request, **kwargs):
        data = {**self.scope(), "counter_x_care_id": self.location_id(request.query_params.get("counter_x_care_id"))}
        return self._transfers("pending", data, "POST")
