from odoo import http

from ..authentication.authenticate_user import care_endpoint
from ..pydantic_models.account_move_payment import (
    AccountMovePaymentApiRequest,
    AccountPaymentCancelApiRequest,
)
from ..resources.account_move_payment import InvoicePaymentUtility


class AccountMovePayment(http.Controller):
    @http.route(
        "/api/account/move/payment",
        type="http",
        auth="public",
        methods=["POST"],
        csrf=False,
        save_session=False,
    )
    @care_endpoint(AccountMovePaymentApiRequest, group="account.group_account_invoice")
    def account_move_payment(self, env, data, **kwargs):
        payment = InvoicePaymentUtility.get_or_create_invoice_payment(env, data)
        return {"payment": {"id": payment.id, "state": payment.state}}

    @http.route(
        "/api/account/move/payment/cancel",
        type="http",
        auth="public",
        methods=["POST"],
        csrf=False,
        save_session=False,
    )
    @care_endpoint(AccountPaymentCancelApiRequest, group="account.group_account_invoice")
    def account_move_payment_cancel(self, env, data, **kwargs):
        payment = InvoicePaymentUtility.cancel(env, data)
        return {"payment": {"id": payment.id, "state": payment.state}}
