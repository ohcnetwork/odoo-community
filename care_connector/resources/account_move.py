from odoo import Command

from ..authentication.authenticate_user import CareError
from .common import by_care_id, document_identity, document_link_values, enrich_document
from .product_product import ProductUtility
from .res_partner import PartnerUtility


class AccountUtility:
    @classmethod
    def get_or_create_account_move(cls, env, data):
        invoice, fingerprint = document_identity(env, "account.move", data)
        links = document_link_values(data)
        if data.facility_id and any(
            entry.facility_external_id and entry.facility_external_id != data.facility_id
            for item in data.invoice_items
            for entry in (item.product_data, item.product_data.category)
        ):
            raise CareError("The invoice includes a charge from a different facility")
        if invoice:
            if invoice.state != "posted":
                raise CareError("The linked invoice is no longer posted")
            cls._check_charge_amounts(invoice, data.invoice_items)
            enrich_document(invoice, data.partner_data.x_care_id, links)
            return invoice
        if data.partner_data.partner_type != "person":
            raise CareError("A patient is required for a CARE invoice")
        if len({item.x_care_id for item in data.invoice_items}) != len(data.invoice_items):
            raise CareError("An invoice cannot repeat a charge item")
        # The unique index also protects concurrent invoices, even if the
        # caller retries the same charges under a different invoice UUID.
        if env["account.move.line"].search_count(
            [
                ("company_id", "=", env.company.id),
                ("parent_state", "=", "posted"),
                ("x_care_id", "in", [item.x_care_id for item in data.invoice_items]),
            ],
            limit=1,
        ):
            raise CareError("A CARE charge is already on a posted invoice in this company")
        partner = PartnerUtility.get_or_create_partner(env, data.partner_data)
        lines = [Command.create(cls._invoice_line(env, item, data.is_refund)) for item in data.invoice_items]
        invoice = env["account.move"].create(
            {
                "company_id": env.company.id,
                "move_type": "out_refund" if data.is_refund else "out_invoice",
                "partner_id": partner.id,
                "x_care_id": data.x_care_id,
                "care_payload_hash": fingerprint,
                **links,
                "invoice_date": data.invoice_date,
                "invoice_date_due": data.due_date,
                "invoice_cash_rounding_id": env.company.care_rounding_id.id,
                "invoice_line_ids": lines,
            }
        )
        if invoice.currency_id != env.company.currency_id or invoice.currency_id.compare_amounts(
            invoice.amount_total, data.care_total
        ):
            raise CareError("Invoice total differs from CARE. Check discounts, tax inclusion and rounding.")
        cls._check_charge_amounts(invoice, data.invoice_items)
        invoice.action_post()
        if invoice.state != "posted":
            raise CareError("Odoo requires review before this invoice can be posted")
        return invoice

    @staticmethod
    def _check_charge_amounts(invoice, items):
        # An invoice-wide cash rounding line can conceal a wrong price, discount
        # or tax. Match every applied CARE line before rounding the final bill.
        lines = {line.x_care_id: line for line in invoice.invoice_line_ids if line.display_type == "product"}
        compare = invoice.currency_id.compare_amounts
        for item in items:
            if item.care_subtotal is None and item.care_line_total is None:
                continue  # Events queued on an older CARE server.
            line = lines.get(item.x_care_id)
            if (
                not line
                or item.care_subtotal is None
                or item.care_line_total is None
                or compare(line.price_subtotal, item.care_subtotal)
                or compare(line.price_total, item.care_line_total)
            ):
                raise CareError("Charge amounts differ from CARE before invoice rounding. Check prices and taxes.")

        if all(item.care_line_total is not None for item in items):
            expected_tax = sum(item.care_line_total - item.care_subtotal for item in items)
            if compare(invoice.amount_tax, expected_tax):
                raise CareError("Total tax differs from CARE. Check the company tax rounding method.")

    @classmethod
    def _invoice_line(cls, env, item, refund):
        product = ProductUtility.get_or_create_product(env, item.product_data, for_invoice=True)
        quantity = abs(item.quantity) if refund else item.quantity
        price = abs(item.sale_price) if refund else item.sale_price
        if quantity <= 0 or price < 0:
            raise CareError("Invalid charge quantity or price")
        taxes = env["product.template"]._care_sale_taxes(item.product_data.taxes)
        values = {
            "product_id": product.id,
            "quantity": quantity,
            "price_unit": price,
            "tax_ids": [Command.set(taxes.ids)],
            "x_care_id": item.x_care_id,
        }
        if item.discounts:
            if not price:
                raise CareError("Cannot discount a zero-priced item")
            total = 0
            for discount in item.discounts:
                if discount.disc_amt is not None:
                    total += abs(discount.disc_amt) * 100 / (price * quantity)
                elif discount.discount_type == "factor":
                    total += discount.rate
                else:
                    total += discount.rate * 100 / price
            if total > 100.000001:
                raise CareError("Discount exceeds the charge amount")
            values["discount"] = min(100, total)
            if "account.discount.group" in env and len(item.discounts) == 1:
                data = item.discounts[0].discount_group
                group = by_care_id(env, "account.discount.group", data.x_care_id)
                if not group:
                    group = env["account.discount.group"].create(
                        {
                            "name": data.name,
                            "x_care_id": data.x_care_id,
                            "company_id": env.company.id,
                        }
                    )
                values["discount_group_id"] = group.id
        return values

    @classmethod
    def cancel(cls, env, data):
        invoice = by_care_id(env, "account.move", data.x_care_id)
        if (
            not invoice
            or invoice.move_type not in {"out_invoice", "out_refund"}
            or not invoice.care_payload_hash
        ):
            raise CareError("No imported CARE invoice found")
        if invoice.state == "cancel":
            return invoice
        if not invoice.try_lock_for_update():
            raise CareError("Another transaction is changing this invoice. Retry later.")
        if (
            invoice.payment_state != "not_paid"
            or invoice.line_ids.matched_debit_ids
            or invoice.line_ids.matched_credit_ids
        ):
            raise CareError("Resolve payments in Odoo before cancelling the invoice")
        invoice.button_cancel()
        return invoice
