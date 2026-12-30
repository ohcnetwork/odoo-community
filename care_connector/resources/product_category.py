from ..authentication.authenticate_user import CareError
from .common import by_care_id


def check_facility(record, data):
    if record and record.x_care_facility_id and data.facility_external_id:
        if record.x_care_facility_id != str(data.facility_external_id):
            raise CareError("This catalog record belongs to another CARE facility")


def catalog_values(data):
    values = {}
    if data.facility_external_id:
        values.update(x_care_facility_id=str(data.facility_external_id), care_slug=data.slug)
    if data.source_revision:
        values["care_source_revision"] = data.source_revision
    return values


class CategoryUtility:
    @classmethod
    def get_or_create_category(cls, env, data, *, reference=False):
        category = by_care_id(env, "product.category", data.x_care_id)
        check_facility(category, data)
        # Product and invoice snapshots reference categories, never rename or reparent a current category.
        if category and (reference or (data.source_revision or 0) < category.care_source_revision):
            return category
        vals = catalog_values(data)
        if data.retired is not None:
            vals["care_retired"] = data.retired
        if category and data.retired:
            # Odoo's product categories have no archive switch. Keep all links and accounting settings.
            category.write(vals)
            return category
        vals["name"] = data.category_name
        if data.parent_x_care_id:
            if data.parent_x_care_id == data.x_care_id:
                raise CareError("A category cannot be its own parent")
            parent = by_care_id(env, "product.category", data.parent_x_care_id)
            if not parent and not reference:
                raise CareError("Import the parent CARE category first")
            check_facility(parent, data)
            if parent:
                vals["parent_id"] = parent.id
        else:
            vals["parent_id"] = False
        if category:
            category.write(vals)
            return category
        return env["product.category"].create(
            {
                **vals,
                "company_id": env.company.id,
                "x_care_id": data.x_care_id,
            }
        )
