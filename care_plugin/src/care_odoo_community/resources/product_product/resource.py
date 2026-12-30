from care_odoo_community.connector.connector import OdooError
from care_odoo_community.resources.product_category.category import send_record
from care_odoo_community.resources.product_category.spec import CategoryData
from care_odoo_community.resources.product_product.spec import ProductData
from care_odoo_community.resources.utils import taxes_for


class OdooProductProductResource:
    def sync_product_to_odoo_api(self, definition, revision: int) -> int:
        status = "retired" if definition.deleted else definition.status
        # Ignore historical pricing on withdrawal. A malformed catalog row must not block other deliveries.
        components = definition.price_components if status == "active" else []
        if not isinstance(components, list) or any(
            not isinstance(c, dict)
            or not c.get("monetary_component_type")
            or (c.get("code") is not None and not isinstance(c["code"], dict))
            for c in components
        ):
            raise OdooError("Invalid service price components")
        prices = [c.get("amount") for c in components if c["monetary_component_type"] == "base"]
        if status == "active" and (len(prices) != 1 or prices[0] is None):
            raise OdooError("A CARE service needs one base price")
        if any(c["monetary_component_type"] == "tax" and c.get("conditions") for c in components):
            raise OdooError("Conditional taxes cannot be assigned as default Odoo service taxes")
        data = ProductData(
            product_name=definition.title,
            x_care_id=str(definition.external_id),
            mrp=prices[0] if status == "active" else 0,
            category=CategoryData.of(definition.category if status == "active" else None),
            taxes=taxes_for(components),
            status=status,
        ).model_dump(mode="json", exclude_none=True)
        data.update(
            facility_external_id=str(definition.facility.external_id),
            slug=None if definition.deleted else definition.slug,
            source_revision=revision,
        )
        return send_record("product", data)
