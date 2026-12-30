"""Create exact dispensing destinations and discover received lots from validated quants."""

from uuid import uuid4

from odoo import Command, _, api, fields, models
from odoo.exceptions import AccessError, ValidationError

from odoo.addons.care_connector.authentication.authenticate_user import CareError


class ResCompany(models.Model):
    _inherit = "res.company"

    care_warehouse_id = fields.Many2one("stock.warehouse", check_company=True, ondelete="restrict")


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    care_warehouse_id = fields.Many2one(
        related="company_id.care_warehouse_id", readonly=False, string="CARE receiving warehouse"
    )


class DispensingStore(models.Model):
    _inherit = "care.stock.location"

    receipt_type_id = fields.Many2one(
        "stock.picking.type", string="Deliver to", readonly=True, check_company=True, ondelete="restrict"
    )

    def _set_missing_vendor_return_types(self):
        """Mirror Odoo's warehouse receipt → delivery pairing for existing CARE stores."""
        for receipt in self.receipt_type_id:
            if receipt.code == "incoming" and not receipt.return_picking_type_id:
                outgoing = receipt.warehouse_id.out_type_id
                if outgoing and outgoing.company_id == receipt.company_id:
                    receipt.return_picking_type_id = outgoing

    @api.model
    def _ensure_stores(self, items):
        if not self.env.user.has_group("stock.group_stock_user") or not self.env.user.has_group(
            "care_connector.group_care_integration"
        ):
            raise AccessError(_("CARE inventory access required."))
        company = self.env.company
        ids = [str(item.location_id) for item in items]
        if len(set(ids)) != len(ids):
            raise CareError("Duplicate store")
        stores = self.search([("company_id", "=", company.id), ("location_uuid", "in", ids)])
        stores.sudo()._set_missing_vendor_return_types()
        existing = {store.location_uuid: store for store in stores}
        warehouse = company.sudo().care_warehouse_id
        result = []
        for item in items:
            location_id, facility_id = str(item.location_id), str(item.facility_id)
            store = existing.get(location_id)
            if not store:
                if not warehouse:
                    warehouse = self.env["stock.warehouse"].search([("company_id", "=", company.id)], limit=2)
                if len(warehouse) != 1 or not warehouse.active or warehouse.company_id != company:
                    raise CareError("Choose a CARE receiving warehouse in Odoo Settings for this company")
                # Never match names or implicitly expose pooled warehouse stock. A dedicated
                # receipt type makes the new shelf selectable on a native purchase order.
                label = f"{item.name} ({location_id[:8]})"
                location = (
                    self.env["stock.location"]
                    .sudo()
                    .create(
                        {
                            "company_id": company.id,
                            "location_id": warehouse.lot_stock_id.id,
                            "usage": "internal",
                            "name": label,
                        }
                    )
                )
                receipt = (
                    self.env["stock.picking.type"]
                    .sudo()
                    .create(
                        {
                            "code": "incoming",
                            "warehouse_id": warehouse.id,
                            "company_id": company.id,
                            "name": f"CARE · {label}",
                            "sequence_code": f"CARE/{location.id}/IN/",
                            "default_location_src_id": self.env.ref("stock.stock_location_suppliers").id,
                            "default_location_dest_id": location.id,
                            # Without a return type Odoo reuses the incoming operation
                            # and routes a vendor return back to this same shelf.
                            "return_picking_type_id": warehouse.out_type_id.id,
                            "use_create_lots": True,
                            "use_existing_lots": True,
                            "sequence": 100,
                        }
                    )
                )
                store = self.sudo().create(
                    {
                        "company_id": company.id,
                        "location_id": location.id,
                        "receipt_type_id": receipt.id,
                        "location_uuid": location_id,
                        "facility_uuid": facility_id,
                    }
                )
            if store.facility_uuid != facility_id or store.location_id.company_id != company:
                raise CareError("A CARE store cannot be moved between facilities or companies")
            result.append({"location_id": location_id, "odoo_location_id": store.location_id.id})
        return result


class ReceivedBatch(models.Model):
    _inherit = "care.stock.batch"

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        if not self.env.su and any(batch.product_id.care_knowledge_uuid for batch in records):
            raise ValidationError(_("CARE creates the batch link automatically after receipt."))
        return records

    @api.model
    def _discover_lots(self):
        """A repeated snapshot also recovers receipts made before a store was connected."""
        if not self.env.user.has_group("care_connector.group_care_integration"):
            return
        company = self.env.company
        stores = self.env["care.stock.location"].search([("company_id", "=", company.id)])
        by_location = {store.location_id.id: store for store in stores}
        stock = self.env["stock.quant"]._read_group(
            [
                ("company_id", "=", company.id),
                ("location_id", "in", list(by_location)),
                ("product_id.care_knowledge_uuid", "!=", False),
                ("product_id.company_id", "=", company.id),
                ("lot_id", "!=", False),
                ("owner_id", "=", False),
                ("package_id", "=", False),
                ("quantity", ">", 0),
            ],
            ["location_id", "product_id", "lot_id"],
        )
        received = {}
        for location, product, lot in stock:
            store = by_location[location.id]
            if product.care_facility_uuid and product.care_facility_uuid != store.facility_uuid:
                continue
            key = (store.facility_uuid, product.id, lot.id)
            received.setdefault(key, set()).add(store.id)
        if not received:
            return
        existing = self.search([("company_id", "=", company.id), ("lot_id", "in", [k[2] for k in received])])
        for batch in existing:
            added = received.pop((batch.facility_uuid, batch.product_id.id, batch.lot_id.id), set())
            new = added.difference(batch.store_ids.ids)
            if new:
                batch.sudo().write({"store_ids": [Command.link(s) for s in sorted(new)]})
        if received:
            self.sudo().create(
                [
                    {
                        "company_id": company.id,
                        "product_id": product_id,
                        "lot_id": lot_id,
                        "product_uuid": str(uuid4()),
                        "facility_uuid": facility,
                        "store_ids": [Command.set(sorted(store_ids))],
                    }
                    for (facility, product_id, lot_id), store_ids in received.items()
                ]
            )


class ReceivedLot(models.Model):
    _inherit = "stock.lot"

    def write(self, vals):
        if {"name", "product_id", "company_id"} & vals.keys():
            changed = self.filtered(
                lambda lot: any(
                    key in vals and vals[key] != current
                    for key, current in (
                        ("name", lot.name),
                        ("product_id", lot.product_id.id),
                        ("company_id", lot.company_id.id),
                    )
                )
            )
            if changed and self.env["care.stock.batch"].sudo().search_count([("lot_id", "in", changed.ids)]):
                raise ValidationError(_("Cannot rename or reassign a lot linked to CARE."))
        return super().write(vals)
