from odoo import http

from ..authentication.authenticate_user import care_endpoint
from ..pydantic_models.product_product import ProductData
from ..resources.product_product import ProductUtility


class ProductProduct(http.Controller):
    @http.route(
        "/api/add/product", type="http", auth="public", methods=["POST"], csrf=False, save_session=False
    )
    @care_endpoint(ProductData, group="product.group_product_manager")
    def create_update_product(self, env, data, **kwargs):
        product = ProductUtility.get_or_create_product(env, data)
        return {"product": {"id": product.id, "x_care_id": product.x_care_id}}
