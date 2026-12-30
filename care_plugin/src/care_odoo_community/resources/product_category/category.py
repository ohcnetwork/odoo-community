from care_odoo_community.connector.connector import OdooConnector, OdooError
from care_odoo_community.resources.product_category.spec import CategoryData


def send_record(key: str, data: dict) -> int:
    response = OdooConnector.call_api(f"api/add/{key}", data)
    record = response.get(key)
    if (
        not isinstance(record, dict)
        or type(record.get("id")) is not int
        or record["id"] <= 0
        or record.get("x_care_id") != data["x_care_id"]
    ):
        raise OdooError(f"Missing or mismatched Odoo {key} acknowledgement")
    return record["id"]


class OdooCategoryResource:
    def sync_category_to_odoo_api(self, category, revision: int) -> int:
        data = CategoryData.of(category).model_dump()
        data.update(
            facility_external_id=str(category.facility.external_id),
            slug=category.slug,
            source_revision=revision,
            retired=category.deleted,
            parent_x_care_id="" if category.deleted else data["parent_x_care_id"],
        )
        return send_record("category", data)
