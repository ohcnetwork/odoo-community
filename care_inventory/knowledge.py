"""One Odoo stock product per company and CARE Product Knowledge identifier."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

from odoo import api, fields, http, models
from odoo.exceptions import AccessError, ValidationError

from odoo.addons.care_connector.authentication.authenticate_user import CareError, care_endpoint


class KnowledgeItem(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    knowledge_id: UUID
    facility_id: UUID | None
    name: str = Field(min_length=1, max_length=512)
    product_type: str = Field(min_length=1, max_length=128)
    unit_system: str = Field(min_length=1, max_length=512)
    unit_code: str = Field(min_length=1, max_length=128)
    unit_display: str = Field(min_length=1, max_length=256)
    slug: str = Field(default="", max_length=255)
    alternate_identifier: str = Field(default="", max_length=255)
    code: str = Field(default="", max_length=512)
    code_system: str = Field(default="", max_length=1024)
    active: StrictBool
    revision: int = Field(strict=True, ge=1, le=2_147_483_647)


class KnowledgeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[KnowledgeItem] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def distinct_products(self):
        if len({item.knowledge_id for item in self.items}) != len(self.items):
            raise ValueError("Send only one revision of a product per request.")
        return self


class CareKnowledge(http.Controller):
    @http.route(
        "/api/care/inventory/knowledge",
        type="http",
        auth="public",
        methods=["POST"],
        csrf=False,
        save_session=False,
    )
    @care_endpoint(KnowledgeRequest, group="stock.group_stock_user")
    def sync_knowledge(self, env, data, **kwargs):
        return {"items": env["product.template"]._care_sync_knowledge(data.items)}


# An RPC caller can provide arbitrary JSON context, but cannot supply this object.
_SYNC_TOKEN = object()
_METADATA = {
    "care_knowledge_slug",
    "care_alternate_identifier",
    "care_clinical_code",
    "care_code_system",
    "care_knowledge_uuid",
    "care_facility_uuid",
    "care_unit_system",
    "care_unit_code",
    "care_unit_display",
    "care_product_type",
    "care_knowledge_active",
    "care_knowledge_revision",
}
_STOCK_IDENTITY = {
    "name",
    "company_id",
    "type",
    "is_storable",
    "tracking",
    "store_by",
    "uom_id",
    "use_expiration_date",
    "active",
    "x_care_id",
}


def _syncing(env):
    return env.su and env.context.get("_care_knowledge_sync") is _SYNC_TOKEN


def _protect(products):
    if any(products.mapped("care_knowledge_uuid")):
        raise ValidationError(
            products.env._(
                "Manage this product's identity and retirement in CARE. Configure purchase packs in Odoo."
            )
        )


class ProductTemplate(models.Model):
    _inherit = "product.template"

    care_knowledge_slug = fields.Char(readonly=True, copy=False)
    care_alternate_identifier = fields.Char(string="CARE alternate identifier", readonly=True, copy=False)
    care_clinical_code = fields.Char(string="Clinical code", readonly=True, copy=False)
    care_code_system = fields.Char(string="Code system", readonly=True, copy=False)
    care_knowledge_url = fields.Char(string="CARE definition", compute="_compute_knowledge_url")

    @api.depends("company_id.care_base_url", "care_facility_uuid", "care_knowledge_slug")
    def _compute_knowledge_url(self):
        for product in self:
            product.care_knowledge_url = product.company_id._care_url(
                "facility",
                product.care_facility_uuid,
                "settings",
                "product_knowledge",
                product.care_knowledge_slug,
            )

    care_knowledge_uuid = fields.Char(string="CARE Product Knowledge ID", readonly=True, copy=False)
    care_facility_uuid = fields.Char(string="CARE stock facility ID", readonly=True, copy=False)
    care_unit_system = fields.Char(string="CARE unit system", readonly=True, copy=False)
    care_unit_code = fields.Char(string="CARE unit code", readonly=True, copy=False)
    care_unit_display = fields.Char(string="CARE dispensing unit", readonly=True, copy=False)
    care_product_type = fields.Char(string="CARE product type", readonly=True, copy=False)
    care_knowledge_active = fields.Boolean(string="Active in CARE", readonly=True, copy=False)
    care_knowledge_revision = fields.Integer(
        string="CARE Product Knowledge revision", readonly=True, copy=False
    )

    _care_knowledge_unique = models.Constraint(
        "UNIQUE(company_id, care_knowledge_uuid)",
        "This CARE Product Knowledge is already linked in this company.",
    )

    @api.model
    def _care_sync_knowledge(self, items):
        user = self.env.user
        if not (
            user.has_group("care_connector.group_care_integration")
            and user.has_group("stock.group_stock_user")
        ):
            raise AccessError(self.env._("CARE inventory integration access required."))
        company = self.env.company
        # Stock users normally cannot create products. Elevate only these allowlisted
        # values for the authenticated company, never a product ID or caller context.
        products = self.sudo().with_context(
            {
                "allowed_company_ids": [company.id],
                "lang": "en_US",
                "active_test": False,
                "_care_knowledge_sync": _SYNC_TOKEN,
            }
        )
        existing = products.search(
            [
                ("company_id", "=", company.id),
                ("care_knowledge_uuid", "in", [str(item.knowledge_id) for item in items]),
            ],
            order="id",
        )
        existing.lock_for_update(allow_referencing=True)
        by_uuid = {product.care_knowledge_uuid: product for product in existing}
        new = []
        for item in items:
            key = str(item.knowledge_id)
            identity = {
                "care_knowledge_uuid": key,
                "care_facility_uuid": str(item.facility_id) if item.facility_id else False,
                "care_product_type": item.product_type,
                "care_unit_system": item.unit_system,
                "care_unit_code": item.unit_code,
            }
            values = {
                "name": item.name,
                "care_unit_display": item.unit_display,
                "care_knowledge_active": item.active,
                "care_knowledge_slug": item.slug or False,
                "care_alternate_identifier": item.alternate_identifier or False,
                "care_clinical_code": item.code or False,
                "care_code_system": item.code_system or False,
                "care_knowledge_revision": item.revision,
            }
            if product := by_uuid.get(key):
                if any(product[field] != value for field, value in identity.items()):
                    raise CareError("CARE facility, product type and dispensing unit cannot change.")
                if item.revision < product.care_knowledge_revision:
                    raise CareError("Stale CARE Product Knowledge revision.")
                if item.revision == product.care_knowledge_revision:
                    if any(product[field] != value for field, value in values.items()):
                        raise CareError("Conflicting CARE Product Knowledge revision.")
                    continue
                # Retirement must preserve the original variant for returns and history.
                product.write(values)
            else:
                new.append(
                    {
                        **identity,
                        **values,
                        "company_id": company.id,
                        "active": True,
                        "purchase_ok": True,
                        "type": "consu",
                        "is_storable": True,
                        "tracking": "lot",
                        "use_expiration_date": True,
                        "expiration_time": 0,
                        "uom_id": self.env.ref("uom.product_uom_unit").id,
                    }
                )
        if new:
            by_uuid.update((product.care_knowledge_uuid, product) for product in products.create(new))
        result = []
        for item in items:
            template = by_uuid[str(item.knowledge_id)]
            variant = template.product_variant_ids
            if len(variant) != 1 or not variant.active or not template.active:
                raise CareError("Expected one active stock variant for each CARE Product Knowledge.")
            result.append(
                {
                    "knowledge_id": template.care_knowledge_uuid,
                    "product_id": variant.id,
                    "revision": template.care_knowledge_revision,
                }
            )
        return result

    @api.model_create_multi
    def create(self, vals_list):
        if not _syncing(self.env) and any(
            _METADATA.intersection(vals) or any(f"default_{field}" in self.env.context for field in _METADATA)
            for vals in vals_list
        ):
            raise ValidationError(self.env._("Only CARE can create Product Knowledge links."))
        return super().create(vals_list)

    def write(self, vals):
        if not _syncing(self.env):
            if _METADATA.intersection(vals):
                raise ValidationError(self.env._("Only CARE can update Product Knowledge links."))
            if _STOCK_IDENTITY.intersection(vals) or vals.get("attribute_line_ids"):
                _protect(self)
        return super().write(vals)

    def _update_field_translations(self, field_name, translations, digest=None, source_lang=""):
        if field_name == "name":
            _protect(self)
        return super()._update_field_translations(field_name, translations, digest, source_lang)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_care_knowledge(self):
        _protect(self)


class ProductVariant(models.Model):
    _inherit = "product.product"

    @api.constrains("product_tmpl_id")
    def _check_care_template(self):
        if not _syncing(self.env):
            _protect(self)

    def write(self, vals):
        if not _syncing(self.env) and {
            "active",
            "product_tmpl_id",
            "product_template_attribute_value_ids",
        }.intersection(vals):
            _protect(self)
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_care_knowledge(self):
        _protect(self)


class ProductAttributeLine(models.Model):
    _inherit = "product.template.attribute.line"

    @api.constrains("product_tmpl_id")
    def _check_care_template(self):
        _protect(self.product_tmpl_id)


class StockLot(models.Model):
    _inherit = "stock.lot"

    def _compute_expiration_date(self):
        # Odoo interprets zero days as expiring on receipt. An unknown batch
        # expiry must stay blank until the actual manufacturer's date is entered.
        manual = self.filtered(
            lambda lot: lot.product_id.care_knowledge_uuid and not lot.product_id.expiration_time
        )
        manual.expiration_date = False
        super(StockLot, self - manual)._compute_expiration_date()


class StockMoveLine(models.Model):
    _inherit = "stock.move.line"

    def _compute_expiration_date(self):
        manual = self.filtered(
            lambda line: (
                line.product_id.care_knowledge_uuid
                and not line.product_id.expiration_time
                and not (line.quant_id.lot_id or line.lot_id)
            )
        )
        super(StockMoveLine, self - manual)._compute_expiration_date()


class StockMove(models.Model):
    _inherit = "stock.move"

    @api.model
    def action_generate_lot_line_vals(self, context_data, mode, first_lot, count, lot_text):
        values = super().action_generate_lot_line_vals(context_data, mode, first_lot, count, lot_text)
        product = self.env["product.product"].browse(context_data.get("default_product_id"))
        if product.care_knowledge_uuid and not product.expiration_time:
            # The bulk wizard supplies its own defaults outside the line compute.
            imported = self.split_lots(lot_text) if mode == "import" else []
            for index, line in enumerate(values):
                if not line.get("lot_id") and not (imported and imported[index].get("expiration_date")):
                    line["expiration_date"] = False
        return values

    def _generate_serial_move_line_commands(self, field_data, location_dest_id=False, origin_move_line=None):
        if self.product_id.care_knowledge_uuid and not self.product_id.expiration_time:
            field_data = [{"expiration_date": False, **line} for line in field_data]
        return super()._generate_serial_move_line_commands(field_data, location_dest_id, origin_move_line)
