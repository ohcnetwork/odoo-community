from decimal import Decimal

from ..authentication.authenticate_user import CareError
from .common import (
    by_care_id,
    check_billing_context,
    document_identity,
    document_link_values,
    enrich_document,
)
from .res_partner import PartnerUtility


class InvoicePaymentUtility:
    @classmethod
    def _route_payment(cls, env, code, direction):
        domain = [
            ("journal_id.company_id", "=", env.company.id),
            ("journal_id.active", "=", True),
            ("payment_type", "=", direction),
        ]
        if code in {"cash", "bank"}:
            domain.extend(
                [
                    ("journal_id.x_care_journal_code", "=", code),
                    ("journal_id.type", "=", code),
                    ("x_care_payment_code", "=", False),
                    ("payment_method_id.code", "=", "manual"),
                ]
            )
        else:
            domain.extend(
                [
                    ("journal_id.type", "=", "bank"),
                    ("x_care_payment_code", "=", code),
                ]
            )
        methods = env["account.payment.method.line"].search(domain, limit=2)
        if len(methods) != 1:
            raise CareError("Configure exactly one payment method for this CARE code and direction")
        journal = methods.journal_id
        if journal.currency_id and journal.currency_id != env.company.currency_id:
            raise CareError("The payment journal must use the company currency")
        return methods

    @classmethod
    def _counter_values(cls, env, data, journal):
        sessions = journal.type == "cash" and "cash.session" in env
        if not data:
            if sessions:
                raise CareError("Choose a billing counter for this cash payment")
            return {}
        counter = by_care_id(env, "bill.counter", data.x_care_id)
        if counter and counter.x_care_facility_id != data.facility_external_id:
            raise CareError("The counter does not belong to this facility")
        cashier = env["res.users"].search(
            [
                ("x_care_id", "=", data.cashier_id),
                ("company_ids", "in", [env.company.id]),
            ],
            limit=1,
        )
        values = {"location": counter.id, "cashier": cashier.id}
        if sessions:
            if not counter or not data.facility_external_id:
                raise CareError("Configure this facility's billing counter in Odoo first")
            session = env["cash.session"].search(
                [
                    ("company_id", "=", env.company.id),
                    ("counter_id", "=", counter.id),
                    ("status", "=", "open"),
                    ("external_user_id", "=", data.cashier_id),
                ],
                limit=2,
            )
            if len(session) != 1:
                raise CareError("Open a cash session at the billing counter first")
            values["cash_session_id"] = session.id
        return values

    @classmethod
    def get_or_create_invoice_payment(cls, env, data):
        currency = env.company.currency_id
        amount = float(data.amount)
        # CARE records up to six decimals. Rounding each tender independently can
        # make two valid-looking payment lines settle a different combined amount.
        if (
            data.amount % Decimal(str(currency.rounding))
            or Decimal(str(currency.round(amount))) != data.amount
        ):
            raise CareError("Payment must be an exact multiple of the company currency's rounding unit")
        payment, fingerprint = document_identity(env, "account.payment", data)
        links = document_link_values(data)
        if (
            data.facility_id
            and data.counter_data
            and str(data.facility_id) != data.counter_data.facility_external_id
        ):
            raise CareError("The payment counter belongs to a different facility")
        if payment:
            if payment.state not in {"paid", "reconciled"}:
                raise CareError("The linked payment is no longer active")
            enrich_document(payment, data.partner_data.x_care_id, links)
            return payment
        if data.partner_data.partner_type != "person":
            raise CareError("A patient is required for a CARE payment")
        direction = "outbound" if data.payment_mode == "send" else "inbound"
        method = cls._route_payment(env, data.journal_input, direction)
        journal = method.journal_id
        metadata = {
            "x_care_id": data.x_care_id,
            "care_payload_hash": fingerprint,
            **links,
            "bank_reference": data.bank_reference,
            **cls._counter_values(env, data.counter_data, journal),
        }
        values = {
            "amount": amount,
            "journal_id": journal.id,
            "payment_method_line_id": method.id,
        }
        if data.journal_x_care_id:
            invoice = by_care_id(env, "account.move", data.journal_x_care_id)
            expected_type = "out_invoice" if direction == "inbound" else "out_refund"
            if (
                not invoice
                or invoice.state != "posted"
                or not invoice.care_payload_hash
                or invoice.move_type != expected_type
                or invoice.currency_id != currency
                or invoice.partner_id.x_care_id != data.partner_data.x_care_id
            ):
                raise CareError("No matching posted invoice for this patient and payment direction")
            check_billing_context(invoice, links)
            if not invoice.try_lock_for_update():
                raise CareError("Another transaction is changing this invoice. Retry later.")
            # Odoo can register manual payments without creating a journal entry.
            # Those receipts have not yet reduced amount_residual.
            unposted = invoice.matched_payment_ids.filtered(
                lambda p: not p.move_id and p.state in {"paid", "reconciled"}
            )
            if any(p.currency_id != currency or len(p.invoice_ids) != 1 for p in unposted):
                raise CareError("Resolve unapplied payments in Odoo before collecting against this invoice")
            balance = invoice.amount_residual - sum(unposted.mapped("amount"))
            if currency.compare_amounts(amount, balance) > 0:
                raise CareError("Payment exceeds this invoice's outstanding balance")
            wizard = (
                env["account.payment.register"]
                .with_context(
                    active_model="account.move",
                    active_ids=invoice.ids,
                    active_id=invoice.id,
                )
                .create({**values, "payment_date": data.payment_date})
            )
            payment = wizard._create_payments()
            if (
                len(payment) != 1
                or payment.payment_type != direction
                or payment.payment_method_line_id != method
                or payment.currency_id != currency
                or currency.compare_amounts(payment.amount, amount)
            ):
                raise CareError("Odoo could not register this payment exactly")
            payment.write(metadata)
        else:
            # A genuine advance has no target invoice. Never fall back to this on a failed lookup.
            partner = PartnerUtility.get_or_create_partner(env, data.partner_data)
            payment = env["account.payment"].create(
                {
                    **metadata,
                    **values,
                    "company_id": env.company.id,
                    "partner_id": partner.id,
                    "partner_type": "customer",
                    "payment_type": direction,
                    "date": data.payment_date,
                }
            )
            payment.action_post()
        if payment.state not in {"paid", "reconciled"}:
            raise CareError("Odoo could not confirm this payment")
        return payment

    @classmethod
    def cancel(cls, env, data):
        payment = by_care_id(env, "account.payment", data.x_care_id)
        if not payment or payment.partner_type != "customer" or not payment.care_payload_hash:
            raise CareError("No imported CARE payment found")
        if payment.state == "canceled":
            return payment
        if not payment.try_lock_for_update():
            raise CareError("Another transaction is changing this payment. Retry later.")
        if payment.state == "reconciled" or payment.is_reconciled:
            raise CareError("Resolve the reconciled payment in Odoo first")
        if "cash_session_id" in payment._fields and payment.cash_session_id:
            payment.cash_session_id._lock_for_balance_change()
        payment.action_cancel()
        return payment
