from decimal import Decimal

from care.emr.models.charge_item import ChargeItem
from care.emr.models.invoice import Invoice

from care_odoo_community.connector.connector import OdooError
from care_odoo_community.resources.account_move.spec import AccountMoveApiRequest, InvoiceItem
from care_odoo_community.resources.product_category.spec import CategoryData
from care_odoo_community.resources.product_product.spec import ProductData
from care_odoo_community.resources.res_partner.spec import PartnerData
from care_odoo_community.resources.utils import format_datetime_to_local_date, get_all_discounts, taxes_for


def build_invoice_payload(invoice: Invoice) -> dict:
    """Capture the applied charges before a later cancellation can detach them."""
    if invoice.account.patient_id != invoice.patient_id:
        raise OdooError("The invoice must belong to the account patient")
    charges = ChargeItem.objects.filter(paid_invoice=invoice).select_related("charge_item_definition__category__parent")
    items = []
    for charge in charges.order_by("id"):
        if (
            charge.account_id != invoice.account_id
            or charge.patient_id != invoice.patient_id
            or charge.facility_id != invoice.facility_id
        ):
            raise OdooError("Invoice contains an unrelated charge")
        definition = charge.charge_item_definition
        components = charge.unit_price_components or []
        base = next((c.get("amount") for c in components if c["monetary_component_type"] == "base"), None)
        if base is None or not charge.quantity:
            raise OdooError("A charge needs a base price and quantity")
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
                sale_price=base,
                x_care_id=str(charge.external_id),
                discounts=get_all_discounts(charge),
            )
        )
    if not items:
        raise OdooError("An issued invoice needs charges")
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
