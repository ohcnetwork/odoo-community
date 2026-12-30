from ..authentication.authenticate_user import CareError
from .common import by_care_id


class CategoryUtility:
    @classmethod
    def get_or_create_category(cls, env, data):
        category = by_care_id(env, "product.category", data.x_care_id)
        vals = {"name": data.category_name}
        if data.parent_x_care_id:
            if data.parent_x_care_id == data.x_care_id:
                raise CareError("A category cannot be its own parent")
            parent = by_care_id(env, "product.category", data.parent_x_care_id)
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
