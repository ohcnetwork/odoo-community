from decimal import Decimal
from enum import Enum

from pydantic import BaseModel

from care_odoo_community.resources.product_category.spec import CategoryData


class TaxData(BaseModel):
    tax_name: str
    tax_code: str | None = None
    tax_percentage: Decimal


class ProductStatus(str, Enum):
    active = "active"
    retired = "retired"
    draft = "draft"


class ProductData(BaseModel):
    product_name: str
    x_care_id: str
    mrp: Decimal
    category: CategoryData
    taxes: list[TaxData] | None = None
    hsn: str | None = None
    status: ProductStatus
