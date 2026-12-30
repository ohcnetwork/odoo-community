from typing import Literal

from pydantic import Field

from . import CareRequest, Identifier
from .product_category import CatalogData, CategoryData


class TaxData(CareRequest):
    tax_name: Identifier
    tax_code: str | None = None
    tax_percentage: float = Field(ge=0)


class ProductData(CatalogData):
    product_name: Identifier
    x_care_id: Identifier
    mrp: float = 0.0
    category: CategoryData
    taxes: list[TaxData] = Field(default_factory=list, max_length=50)
    hsn: str | None = None
    status: Literal["active", "retired", "draft"] | None = None
