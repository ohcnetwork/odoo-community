from care.emr.models.payment_reconciliation import PaymentReconciliation
from care.utils.rounding.rounding import care_round

from care_odoo_community.connector.connector import CareValidationError
from care_odoo_community.resources.account_move_payment.spec import (
    AccountMovePaymentApiRequest,
    BillCounterData,
    JournalType,
)
from care_odoo_community.resources.res_partner.spec import PartnerData
from care_odoo_community.resources.utils import format_datetime_to_local_date
from care_odoo_community.settings import plugin_settings


def journal_type_for(payment: PaymentReconciliation) -> JournalType:
    methods = {
        "cash": JournalType.cash,
        "ccca": JournalType.card,
        "debc": JournalType.debit,
        "cchk": JournalType.bank,
        "chck": JournalType.bank,
        "ddpo": JournalType.bank,
        "upi": JournalType.upi,
    }
    if payment.method not in methods:
        raise CareValidationError("Choose a supported payment method")
    return methods[payment.method]


def counter_for(payment: PaymentReconciliation) -> BillCounterData | None:
    if not plugin_settings.CARE_ODOO_CASH_SESSIONS or payment.method != "cash":
        return None
    if not payment.location or not payment.created_by or payment.location.facility_id != payment.facility_id:
        raise CareValidationError("Choose a billing counter and cashier in this facility")
    return BillCounterData(
        x_care_id=str(payment.location.external_id),
        cashier_id=str(payment.created_by.external_id),
        counter_name=payment.location.name,
        facility_external_id=str(payment.facility.external_id),
    )


def build_payment_payload(payment: PaymentReconciliation) -> dict:
    target = payment.target_invoice
    if target:
        if (
            target.account_id != payment.account_id
            or target.facility_id != payment.facility_id
            or target.patient_id != payment.account.patient_id
        ):
            raise CareValidationError("The invoice must belong to the payment account and patient")
        if target.deleted or target.status not in {"issued", "balanced"}:
            raise CareValidationError("Issue the matching invoice before recording the payment")
        if target.is_refund != payment.is_credit_note:
            raise CareValidationError("A refund must target a credit note and a receipt must target a sale invoice")
    if not payment.amount or (payment.amount < 0 and not payment.is_credit_note):
        raise CareValidationError("Choose a positive payment or record a refund")
    # CARE stores six decimals. Never silently change the payment to fit the
    # currency, even when the invoice itself was rounded to whole units.
    if care_round(payment.amount) != payment.amount:
        raise CareValidationError("Payment amount exceeds the configured accounting precision")
    return AccountMovePaymentApiRequest(
        facility_id=str(payment.facility.external_id),
        account_id=str(payment.account.external_id),
        journal_x_care_id=str(target.external_id) if target else None,
        x_care_id=str(payment.external_id),
        amount=abs(payment.amount),
        journal_input=journal_type_for(payment),
        bank_reference=payment.reference_number,
        payment_date=format_datetime_to_local_date(payment.payment_datetime or payment.created_date),
        payment_mode="send" if payment.is_credit_note else "receive",
        partner_data=PartnerData.patient(payment.account.patient),
        counter_data=counter_for(payment),
    ).model_dump(mode="json", exclude_none=True)
