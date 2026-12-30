from care_odoo_community.connector.connector import OdooConnector
from care_odoo_community.resources.product_category.spec import CategoryData
from care_odoo_community.resources.product_product.spec import ProductData
from care_odoo_community.resources.utils import taxes_for


class OdooProductProductResource:
    def sync_product_to_odoo_api(self, charge_item_definition) -> int:
        components = charge_item_definition.price_components or []
        base = next((c["amount"] for c in components if c["monetary_component_type"] == "base"), 0)
        data = ProductData(
            product_name=charge_item_definition.title,
            x_care_id=str(charge_item_definition.external_id),
            mrp=base,
            category=CategoryData.of(charge_item_definition.category),
            taxes=taxes_for(components),
            status=charge_item_definition.status,
        ).model_dump(mode="json", exclude_none=True)
        return OdooConnector.call_api("api/add/product", data)["product"]["id"]
