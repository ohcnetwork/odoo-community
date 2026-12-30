from odoo import Command

from ..authentication.authenticate_user import CareError
from .common import by_care_id
from .product_category import CategoryUtility


class ProductUtility:
    @classmethod
    def get_or_create_product(cls, env, data, *, for_invoice=False):
        """CARE charges are service products. Stock valuation and lots belong to Odoo."""
        template = by_care_id(env, "product.template", data.x_care_id)
        if template and (template.type != "service" or len(template.product_variant_ids) != 1):
            raise CareError("A CARE charge must be linked to a single service product")
        if template and for_invoice:
            # Historical charge snapshots must not overwrite current catalog prices.
            return template.product_variant_ids

        category = CategoryUtility.get_or_create_category(env, data.category)
        products = env["product.template"]
        taxes = products._care_sale_taxes(data.taxes)
        vals = {
            "name": data.product_name,
            "list_price": data.mrp,
            "categ_id": category.id,
            "taxes_id": [Command.set(taxes.ids)],
            **products._care_local_values(data),
        }
        if template:
            template.write(vals)
        else:
            template = products.create(
                {
                    **vals,
                    "company_id": env.company.id,
                    "x_care_id": data.x_care_id,
                    "type": "service",
                    "purchase_ok": False,
                }
            )
        if data.status:
            template.active = data.status != "retired"
        return template.with_context(active_test=False).product_variant_ids.ensure_one()
