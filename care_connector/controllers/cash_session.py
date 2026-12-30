from odoo import http

from ..authentication.authenticate_user import care_endpoint
from ..pydantic_models.cash_session import (
    CancelTransferRequest,
    CloseSessionRequest,
    CreateTransferRequest,
    FacilityRequest,
    OpenSessionRequest,
    ResolveTransferRequest,
    SessionListRequest,
    SessionRequest,
    TransferListRequest,
)
from ..resources.cash_session import CashSessionUtility


def cash_endpoint(schema):
    return care_endpoint(schema, group="account.group_account_invoice")


class CashSessionController(http.Controller):
    @http.route(
        "/api/care/cash/session", type="http", auth="public", methods=["POST"], csrf=False, save_session=False
    )
    @cash_endpoint(OpenSessionRequest)
    def open_session(self, env, data, **kwargs):
        return {"session": CashSessionUtility.open_session(env, data)}

    @http.route(
        "/api/care/cash/session/close",
        type="http",
        auth="public",
        methods=["PUT", "POST"],
        csrf=False,
        save_session=False,
    )
    @cash_endpoint(CloseSessionRequest)
    def close_session(self, env, data, **kwargs):
        return {"session": CashSessionUtility.close_session(env, data)}

    @http.route(
        "/api/care/cash/session/current",
        type="http",
        auth="public",
        methods=["POST"],
        csrf=False,
        save_session=False,
    )
    @cash_endpoint(SessionRequest)
    def get_current_session(self, env, data, **kwargs):
        return {"session": CashSessionUtility.get_current_session(env, data)}

    @http.route(
        "/api/care/cash/session/list", type="http", auth="public", methods=["GET"], save_session=False
    )
    @cash_endpoint(SessionListRequest)
    def list_sessions(self, env, data, **kwargs):
        sessions = CashSessionUtility.list_sessions(env, data)
        return {"sessions": sessions, "count": len(sessions)}

    @http.route(
        "/api/care/cash/transfer",
        type="http",
        auth="public",
        methods=["POST"],
        csrf=False,
        save_session=False,
    )
    @cash_endpoint(CreateTransferRequest)
    def create_transfer(self, env, data, **kwargs):
        return {"transfer": CashSessionUtility.create_transfer(env, data)}

    @http.route(
        "/api/care/cash/transfer/<int:transfer_id>/accept",
        type="http",
        auth="public",
        methods=["PUT", "POST"],
        csrf=False,
        save_session=False,
    )
    @cash_endpoint(ResolveTransferRequest)
    def accept_transfer(self, env, data, transfer_id, **kwargs):
        return {"transfer": CashSessionUtility.resolve_transfer(env, transfer_id, data, "accept")}

    @http.route(
        "/api/care/cash/transfer/<int:transfer_id>/reject",
        type="http",
        auth="public",
        methods=["PUT", "POST"],
        csrf=False,
        save_session=False,
    )
    @cash_endpoint(ResolveTransferRequest)
    def reject_transfer(self, env, data, transfer_id, **kwargs):
        return {"transfer": CashSessionUtility.resolve_transfer(env, transfer_id, data, "reject")}

    @http.route(
        "/api/care/cash/transfer/<int:transfer_id>/cancel",
        type="http",
        auth="public",
        methods=["PUT", "POST"],
        csrf=False,
        save_session=False,
    )
    @cash_endpoint(CancelTransferRequest)
    def cancel_transfer(self, env, data, transfer_id, **kwargs):
        return {"transfer": CashSessionUtility.resolve_transfer(env, transfer_id, data, "cancel")}

    @http.route(
        "/api/care/cash/transfer/list", type="http", auth="public", methods=["GET"], save_session=False
    )
    @cash_endpoint(TransferListRequest)
    def list_transfers(self, env, data, **kwargs):
        transfers = CashSessionUtility.list_transfers(env, data)
        return {"transfers": transfers, "count": len(transfers)}

    @http.route(
        "/api/care/cash/transfer/pending",
        type="http",
        auth="public",
        methods=["POST"],
        csrf=False,
        save_session=False,
    )
    @cash_endpoint(SessionRequest)
    def get_pending_transfers(self, env, data, **kwargs):
        transfers = CashSessionUtility.get_pending_transfers(env, data)
        return {"transfers": transfers, "count": len(transfers)}

    @http.route("/api/care/cash/counters", type="http", auth="public", methods=["GET"], save_session=False)
    @cash_endpoint(FacilityRequest)
    def list_counters(self, env, data, **kwargs):
        counters = CashSessionUtility.list_counters(env, data)
        return {"counters": counters, "count": len(counters)}
