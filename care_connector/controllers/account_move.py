from odoo import http

from ..authentication.authenticate_user import care_endpoint
from ..pydantic_models.account_move import (
    AccountMoveApiRequest,
    AccountMoveReturnApiRequest,
    BillingLinkRequest,
)
from ..resources.account_move import AccountUtility
from ..resources.common import link_existing_document


class AccountMove(http.Controller):
    @http.route(
        "/api/account/move", type="http", auth="public", methods=["POST"], csrf=False, save_session=False
    )
    @care_endpoint(AccountMoveApiRequest, group="account.group_account_invoice")
    def account_move(self, env, data, **kwargs):
        invoice = AccountUtility.get_or_create_account_move(env, data)
        return {"invoice": {"id": invoice.id, "name": invoice.name, "amount_total": invoice.amount_total}}

    @http.route(
        "/api/account/move/return",
        type="http",
        auth="public",
        methods=["POST"],
        csrf=False,
        save_session=False,
    )
    @care_endpoint(AccountMoveReturnApiRequest, group="account.group_account_invoice")
    def account_move_return(self, env, data, **kwargs):
        invoice = AccountUtility.cancel(env, data)
        return {"invoice": {"id": invoice.id, "name": invoice.name}}

    @http.route(
        "/api/care/billing/link", type="http", auth="public", methods=["POST"], csrf=False, save_session=False
    )
    @care_endpoint(BillingLinkRequest, group="account.group_account_invoice")
    def link_document(self, env, data, **kwargs):
        document = link_existing_document(env, data)
        return {"document": {"id": document.id}}
