from datetime import date
from typing import Literal

from pydantic import Field

from . import CareRequest, Identifier
from .discounts import InvoiceDiscounts
from .product_product import ProductData
from .res_partner import PartnerData


class InvoiceItem(CareRequest):
    product_data: ProductData
    quantity: float
    sale_price: float
    x_care_id: Identifier
    discounts: list[InvoiceDiscounts] | None = None


class AccountMoveApiRequest(CareRequest):
    x_care_id: Identifier
    bill_type: Literal["customer"] = "customer"
    invoice_date: date
    due_date: date
    partner_data: PartnerData
    invoice_items: list[InvoiceItem] = Field(min_length=1, max_length=5000)
    care_total: float = Field(ge=0)
    is_refund: bool = False


class AccountMoveReturnApiRequest(CareRequest):
    x_care_id: Identifier
    reason: str | None = None
