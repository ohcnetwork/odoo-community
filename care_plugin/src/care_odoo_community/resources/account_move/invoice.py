from decimal import Decimal

from care.emr.models.charge_item import ChargeItem
from care.emr.models.invoice import Invoice

from care_odoo_community.connector.connector import CareValidationError
from care_odoo_community.resources.account_move.spec import AccountMoveApiRequest, InvoiceItem
from care_odoo_community.resources.product_category.spec import CategoryData
from care_odoo_community.resources.product_product.spec import ProductData
from care_odoo_community.resources.res_partner.spec import PartnerData
from care_odoo_community.resources.utils import (
    format_datetime_to_local_date,
    get_all_discounts,
    taxes_for,
    validate_price_components,
)


def _charge_amounts(charge, base):
    # CARE applies surcharges to the base before discounts and taxes. Use
    # persisted line amounts, including the original component rounding, for
    # both patient invoices and negative credit-note charges.
    amounts = {}
    for component in charge.total_price_components or []:
        kind = component["monetary_component_type"]
        if kind in ("base", "surcharge", "tax", "discount"):
            if component.get("amount") is None:
                raise CareValidationError("An applied charge component has no amount")
            amounts[kind] = amounts.get(kind, Decimal(0)) + Decimal(str(component["amount"]))
    if (
        any(c["monetary_component_type"] == "surcharge" for c in charge.unit_price_components)
        and "surcharge" not in amounts
    ):
        raise CareValidationError("A surcharge needs its applied amount before invoicing")
    price = Decimal(str(base))
    if amounts.get("surcharge"):
        price += amounts["surcharge"] / abs(charge.quantity)
    if charge.total_price is None:
        if amounts:
            raise CareValidationError("An applied charge needs its total price")
        return price, None, None
    total = charge.total_price
    tax = amounts.get("tax", Decimal(0))
    return price, abs(total - tax), abs(total)


def build_invoice_payload(invoice: Invoice) -> dict:
    """Capture the applied charges before a later cancellation can detach them."""
    if invoice.account.patient_id != invoice.patient_id:
        raise CareValidationError("The invoice must belong to the account patient")
    charges = ChargeItem.objects.filter(paid_invoice=invoice).select_related("charge_item_definition__category__parent")
    items = []
    for charge in charges.order_by("id"):
        if (
            charge.account_id != invoice.account_id
            or charge.patient_id != invoice.patient_id
            or charge.facility_id != invoice.facility_id
        ):
            raise CareValidationError("Invoice contains an unrelated charge")
        definition = charge.charge_item_definition
        components = charge.unit_price_components or []
        validate_price_components(components)
        validate_price_components(charge.total_price_components or [])
        bases = [c.get("amount") for c in components if c["monetary_component_type"] == "base"]
        if len(bases) != 1 or bases[0] is None or not charge.quantity:
            raise CareValidationError("A charge needs one base price and a quantity")
        base = bases[0]
        price, subtotal, total = _charge_amounts(charge, base)
        product = ProductData(
            product_name=definition.title if definition else charge.title,
            x_care_id=str(definition.external_id) if definition else f"charge-{charge.external_id}",
            mrp=abs(Decimal(str(base))),
            category=CategoryData.of(definition.category if definition else None),
            status=definition.status if definition else "active",
            taxes=taxes_for(components),
        )
        items.append(
            InvoiceItem(
                product_data=product,
                quantity=charge.quantity,
                sale_price=price,
                care_subtotal=subtotal,
                care_line_total=total,
                x_care_id=str(charge.external_id),
                discounts=get_all_discounts(charge),
            )
        )
    if not items:
        raise CareValidationError("An issued invoice needs charges")
    # CARE permits a blank issue date. Freeze the issuance timestamp in this event.
    date = format_datetime_to_local_date(invoice.issue_date or invoice.modified_date)
    return AccountMoveApiRequest(
        facility_id=str(invoice.facility.external_id),
        account_id=str(invoice.account.external_id),
        invoice_number=(invoice.number or "").strip() or None,
        partner_data=PartnerData.patient(invoice.patient),
        invoice_items=items,
        invoice_date=date,
        due_date=date,
        x_care_id=str(invoice.external_id),
        care_total=abs(invoice.total_gross),
        is_refund=invoice.is_refund,
    ).model_dump(mode="json", exclude_none=True)
