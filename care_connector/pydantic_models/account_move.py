from datetime import date
from typing import Literal
from uuid import UUID

from pydantic import Field

from . import CareRequest, Identifier
from .discounts import InvoiceDiscounts
from .product_product import ProductData
from .res_partner import PartnerData


class InvoiceItem(CareRequest):
    product_data: ProductData
    quantity: float
    sale_price: float
    care_subtotal: float | None = Field(default=None, ge=0)
    care_line_total: float | None = Field(default=None, ge=0)
    x_care_id: Identifier
    discounts: list[InvoiceDiscounts] | None = None


class AccountMoveApiRequest(CareRequest):
    facility_id: UUID | None = None
    account_id: UUID | None = None
    x_care_id: Identifier
    bill_type: Literal["customer"] = "customer"
    invoice_number: str | None = Field(default=None, min_length=1, max_length=1000)
    invoice_date: date
    due_date: date
    partner_data: PartnerData
    invoice_items: list[InvoiceItem] = Field(min_length=1, max_length=5000)
    care_total: float = Field(ge=0)
    is_refund: bool = False


class AccountMoveReturnApiRequest(CareRequest):
    x_care_id: Identifier
    reason: str | None = None


class BillingLinkRequest(CareRequest):
    document_type: Literal["invoice", "payment"]
    odoo_id: int = Field(gt=0, strict=True)
    x_care_id: UUID
    patient_id: UUID
    facility_id: UUID
    account_id: UUID
    invoice_number: str | None = Field(default=None, min_length=1, max_length=1000)
