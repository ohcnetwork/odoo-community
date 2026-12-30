from typing import Literal

from pydantic import Field

from . import CareRequest, Identifier


class DiscountGroup(CareRequest):
    x_care_id: Identifier
    name: Identifier


class InvoiceDiscounts(CareRequest):
    discount_group: DiscountGroup
    discount_type: Literal["amount", "factor"]
    rate: float = Field(ge=0)
    disc_amt: float | None = None
