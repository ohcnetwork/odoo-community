from decimal import Decimal

from django.utils import timezone

from care_odoo_community.connector.connector import CareValidationError
from care_odoo_community.resources.account_move.spec import DiscountGroup, DiscountType, InvoiceDiscounts
from care_odoo_community.resources.product_product.spec import TaxData


def validate_price_components(components):
    if not isinstance(components, list) or any(
        not isinstance(c, dict)
        or not c.get("monetary_component_type")
        or (c.get("code") is not None and not isinstance(c["code"], dict))
        for c in components
    ):
        raise CareValidationError("Check the price components for each charge")


def taxes_for(components):
    taxes = []
    for component in components:
        if component["monetary_component_type"] != "tax":
            continue
        code = component.get("code") or {}
        name = code.get("display") or code.get("code")
        if not name or component.get("factor") is None:
            raise CareValidationError("Specify a name and percentage for each tax")
        taxes.append(TaxData(tax_name=name, tax_code=code.get("code"), tax_percentage=component["factor"]))
    return taxes


def get_all_discounts(charge_item):
    # Total components contain only applied discounts, in contrast to all eligible unit rates.
    discounts = []
    for component in charge_item.total_price_components or []:
        if component["monetary_component_type"] != "discount":
            continue
        code = component.get("code") or {}
        amount = Decimal(str(component["amount"]))
        discounts.append(
            InvoiceDiscounts(
                discount_group=DiscountGroup(
                    x_care_id=code.get("code") or "other",
                    name=code.get("display") or code.get("code") or "Other discount",
                ),
                discount_type=DiscountType.amount,
                rate=abs(amount),
                disc_amt=amount,
            )
        )
    return discounts or None


def format_name(user):
    parts = (user.prefix, user.first_name, user.last_name, user.suffix)
    return " ".join(part.strip() for part in parts if part and part.strip()) or user.username


def format_datetime_to_local_date(dt, fmt="%Y-%m-%d"):
    return timezone.localtime(dt).strftime(fmt)
