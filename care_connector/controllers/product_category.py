from odoo import http

from ..authentication.authenticate_user import care_endpoint
from ..pydantic_models.product_category import CategoryData
from ..resources.product_category import CategoryUtility


class ProductCategory(http.Controller):
    @http.route(
        "/api/add/category", type="http", auth="public", methods=["POST"], csrf=False, save_session=False
    )
    @care_endpoint(CategoryData, group="product.group_product_manager")
    def create_update_category(self, env, data, **kwargs):
        category = CategoryUtility.get_or_create_category(env, data)
        return {"category": {"id": category.id, "x_care_id": category.x_care_id}}
