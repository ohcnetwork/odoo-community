from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel

from care_odoo_community.resources.product_product.spec import ProductData
from care_odoo_community.resources.res_partner.spec import PartnerData


class DiscountGroup(BaseModel):
    x_care_id: str
    name: str


class DiscountType(StrEnum):
    amount = "amount"
    factor = "factor"


class InvoiceDiscounts(BaseModel):
    discount_group: DiscountGroup
    discount_type: DiscountType
    rate: Decimal
    disc_amt: Decimal


class InvoiceItem(BaseModel):
    product_data: ProductData
    quantity: Decimal
    sale_price: Decimal
    care_subtotal: Decimal | None = None
    care_line_total: Decimal | None = None
    x_care_id: str
    discounts: list[InvoiceDiscounts] | None = None


class AccountMoveApiRequest(BaseModel):
    facility_id: str
    account_id: str
    invoice_number: str | None
    x_care_id: str
    invoice_date: str
    due_date: str
    partner_data: PartnerData
    invoice_items: list[InvoiceItem]
    care_total: Decimal
    is_refund: bool
