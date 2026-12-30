from datetime import timezone
from decimal import Decimal
from uuid import UUID

from odoo import Command, _, api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.addons.care_connector.authentication.authenticate_user import CareError


def _validate_ids(*values):
    try:
        if all(value and str(UUID(value)) == value for value in values):
            return
    except ValueError:
        pass
    raise ValidationError(_("Enter the lowercase CARE UUID including hyphens."))


class CareStockLocation(models.Model):
    _name = "care.stock.location"
    _description = "CARE dispensing location"
    _rec_name = "location_id"
    _check_company_auto = True

    company_id = fields.Many2one("res.company", required=True, default=lambda self: self.env.company)
    location_id = fields.Many2one(
        "stock.location",
        required=True,
        check_company=True,
        ondelete="restrict",
        domain="[('usage', '=', 'internal'), ('company_id', '=', company_id)]",
    )
    facility_uuid = fields.Char("CARE facility UUID", required=True)
    location_uuid = fields.Char("CARE location UUID", required=True)
    care_url = fields.Char("CARE inventory", compute="_compute_care_url")
    suspended = fields.Boolean(help="Report zero availability while the location is suspended.")

    _unique_location = models.Constraint("UNIQUE(location_id)", "This stock location is already mapped.")
    _unique_uuid = models.Constraint("UNIQUE(location_uuid)", "This CARE location is already mapped.")

    @api.depends("company_id.care_base_url", "facility_uuid", "location_uuid")
    def _compute_care_url(self):
        for store in self:
            store.care_url = bool(store.company_id) and store.company_id._care_url(
                "facility", store.facility_uuid, "locations", store.location_uuid, "inventory", "summary"
            )

    @api.constrains("location_id", "company_id", "facility_uuid", "location_uuid")
    def _check_mapping(self):
        for store in self:
            _validate_ids(store.facility_uuid, store.location_uuid)
            if store.location_id.usage != "internal" or store.location_id.company_id != store.company_id:
                raise ValidationError(_("Choose an internal location owned by this company."))

    def action_unmapped_stock(self):
        """Help the pharmacist spot a newly received lot before the next dispense."""
        if not self.env.user.has_group("stock.group_stock_manager"):
            raise AccessError(_("An inventory administrator must review mappings."))
        self.check_access("read")
        stores = self or self.search([("company_id", "=", self.env.company.id)])
        batches = self.env["care.stock.batch"].search([("store_ids", "in", stores.ids)])
        mapped = {
            (store.location_id.id, batch.product_id.id, batch.lot_id.id)
            for batch in batches
            for store in batch.store_ids
        }
        stock = self.env["stock.quant"].search(
            [
                ("location_id", "in", stores.location_id.ids),
                ("company_id", "=", self.env.company.id),
                ("quantity", ">", 0),
                ("owner_id", "=", False),
                ("package_id", "=", False),
                ("product_id.tracking", "!=", "serial"),
            ]
        )
        unmapped = [
            quant.id
            for quant in stock
            if (quant.location_id.id, quant.product_id.id, quant.lot_id.id) not in mapped
        ]
        return {
            "type": "ir.actions.act_window",
            "name": _("Unmapped stock"),
            "res_model": "stock.quant",
            "views": [(self.env.ref("care_inventory.unmapped_list").id, "list")],
            "domain": [("id", "in", unmapped)],
            "help": _("No unmapped lots or products found on these dispensing shelves."),
        }

    def write(self, vals):
        if set(vals) - {"suspended"}:
            raise ValidationError(
                _("A dispensing location cannot be remapped. Suspend it to stop dispensing.")
            )
        return super().write(vals)


class CareStockBatch(models.Model):
    _name = "care.stock.batch"
    _description = "CARE product and lot"
    _rec_name = "product_id"
    _check_company_auto = True

    company_id = fields.Many2one("res.company", required=True, default=lambda self: self.env.company)
    facility_uuid = fields.Char("CARE facility UUID", required=True)
    product_uuid = fields.Char(
        "CARE product UUID",
        required=True,
        help="Use the batch-specific CARE Product ID.",
    )
    care_url = fields.Char("CARE product", compute="_compute_care_url")
    product_id = fields.Many2one(
        "product.product",
        required=True,
        check_company=True,
        ondelete="restrict",
        domain="[('is_storable', '=', True), ('tracking', '!=', 'serial')]",
    )
    lot_id = fields.Many2one(
        "stock.lot",
        check_company=True,
        ondelete="restrict",
        domain="[('product_id', '=', product_id)]",
    )
    store_ids = fields.Many2many(
        "care.stock.location",
        string="Dispensing locations",
        required=True,
        check_company=True,
        domain="[('facility_uuid', '=', facility_uuid), ('company_id', '=', company_id)]",
    )
    suspended = fields.Boolean(help="Report zero availability at every mapped location.")
    _unique_uuid = models.Constraint("UNIQUE(product_uuid)", "This CARE product is already mapped.")
    last_event = fields.Char(readonly=True, copy=False)
    _unique_lot = models.UniqueIndex(
        "(facility_uuid, product_id, COALESCE(lot_id, 0))",
        "This product and lot already have a CARE product at the facility.",
    )

    @api.depends("company_id.care_base_url", "facility_uuid", "product_uuid")
    def _compute_care_url(self):
        for batch in self:
            batch.care_url = bool(batch.company_id) and batch.company_id._care_url(
                "facility", batch.facility_uuid, "settings", "product", batch.product_uuid
            )

    @api.depends("product_id.display_name", "lot_id.name", "product_uuid")
    def _compute_display_name(self):
        for batch in self:
            values = [batch.product_id.display_name, batch.lot_id.name, (batch.product_uuid or "")[:8]]
            batch.display_name = " · ".join(filter(None, values))

    @api.constrains("product_id", "lot_id", "store_ids", "facility_uuid", "product_uuid")
    def _check_mapping(self):
        for batch in self:
            _validate_ids(batch.facility_uuid, batch.product_uuid)
            if not batch.store_ids or any(
                store.facility_uuid != batch.facility_uuid for store in batch.store_ids
            ):
                raise ValidationError(_("Choose dispensing locations in this facility."))
            if (
                batch.product_id.care_facility_uuid
                and batch.product_id.care_facility_uuid != batch.facility_uuid
            ):
                raise ValidationError(_("This CARE product belongs to another facility."))
            if not batch._valid_product():
                raise ValidationError(
                    _(
                        "Choose a stockable product and exactly its lot when tracked. Serial numbers are unsupported."
                    )
                )

    def _valid_product(self):
        product = self.product_id
        return product.is_storable and (
            (not product.tracking and not self.lot_id)
            or (product.tracking == "lot" and self.lot_id.product_id == product)
        )

    def write(self, vals):
        if self.env.su and set(vals) == {"last_event"}:
            return super().write(vals)
        if set(vals) - {"suspended", "store_ids"}:
            raise ValidationError(_("A batch cannot be remapped. Suspend it to stop dispensing."))
        if not self.env.su and "store_ids" in vals and any(b.product_id.care_knowledge_uuid for b in self):
            raise ValidationError(_("Receive or transfer stock to add a CARE location."))
        old = {batch.id: batch.store_ids for batch in self}
        result = super().write(vals)
        if any(old[batch.id] - batch.store_ids for batch in self):
            raise ValidationError(_("Mapped locations cannot be removed. Transfer remaining stock in Odoo."))
        return result

    def _available_for_issue(self, store):
        location = store.location_id
        expiry = self.lot_id.expiration_date
        return (
            not self.suspended
            and not store.suspended
            and self.product_id.active
            and (
                not self.product_id.care_knowledge_uuid
                or (
                    self.product_id.care_knowledge_active
                    and self.product_id.uom_id == self.env.ref("uom.product_uom_unit")
                    and expiry
                )
            )
            and self._valid_product()
            and location.active
            and location.usage == "internal"
            and location.company_id == self.company_id
            and (not expiry or expiry > fields.Datetime.now())
        )

    @api.model
    def _snapshot(self):
        if not self.env.user.has_group("stock.group_stock_user"):
            raise AccessError(_("Inventory access required."))
        self._discover_lots()
        batches = self.search([("company_id", "=", self.env.company.id)])
        # Never include child shelves, consignment or sealed packages. Every quantity
        # must be issuable from this exact source without breaking a reservation.
        totals = self.env["stock.quant"]._read_group(
            [
                ("company_id", "=", self.env.company.id),
                ("owner_id", "=", False),
                ("package_id", "=", False),
                ("product_id", "in", batches.product_id.ids),
                ("location_id", "in", batches.store_ids.location_id.ids),
            ],
            ["location_id", "product_id", "lot_id"],
            ["quantity:sum", "reserved_quantity:sum"],
        )
        available = {
            (loc.id, product.id, lot.id): max(0, round(qty - reserved, 6))
            for loc, product, lot, qty, reserved in totals
        }
        items = []
        for batch in batches:
            expiry = batch.lot_id.expiration_date
            product = batch.product_id
            identity = {}
            if product.care_knowledge_uuid:
                if product.uom_id != self.env.ref("uom.product_uom_unit"):
                    raise CareError("A CARE product has an invalid inventory unit")
                identity = {
                    "knowledge_id": product.care_knowledge_uuid,
                    "odoo_product_id": product.id,
                    "unit_system": product.care_unit_system,
                    "unit_code": product.care_unit_code,
                }
            for store in batch.store_ids:
                key = (store.location_id.id, batch.product_id.id, batch.lot_id.id)
                qty = available.get(key, 0) if batch._available_for_issue(store) else 0
                items.append(
                    {
                        **identity,
                        "facility_id": batch.facility_uuid,
                        "location_id": store.location_uuid,
                        "odoo_location_id": store.location_id.id,
                        "product_id": batch.product_uuid,
                        "lot_number": batch.lot_id.name or None,
                        "expiration_date": expiry.replace(tzinfo=timezone.utc).isoformat()
                        if expiry
                        else None,
                        "quantity": format(qty, ".6f"),
                    }
                )
        return items


class CareStockEvent(models.Model):
    _name = "care.stock.event"
    _description = "CARE dispensing movement"
    _rec_name = "event_id"
    _order = "id desc"
    _check_company_auto = True

    company_id = fields.Many2one("res.company", required=True)
    event_id = fields.Char("CARE event", required=True)
    dispense_uuid = fields.Char("CARE dispense UUID", index=True)
    destination_id = fields.Many2one("care.stock.location", check_company=True, ondelete="restrict")
    transfer_order_uuid = fields.Char("CARE delivery order UUID")
    return_order_uuid = fields.Char("CARE return order UUID")
    care_url = fields.Char("CARE order", compute="_compute_care_url")
    care_dispense_url = fields.Char("Original dispense", compute="_compute_care_url")
    batch_id = fields.Many2one("care.stock.batch", required=True, check_company=True, ondelete="restrict")
    store_id = fields.Many2one("care.stock.location", required=True, check_company=True, ondelete="restrict")
    quantity = fields.Float(required=True, digits="Product Unit")
    move_id = fields.Many2one("stock.move", required=True, check_company=True, ondelete="restrict")

    origin_location_id = fields.Many2one(related="move_id.location_id", string="From")
    target_location_id = fields.Many2one(related="move_id.location_dest_id", string="To")
    movement = fields.Selection(
        [
            ("dispense", "Dispense"),
            ("return", "Patient return"),
            ("cancel", "Dispense reversal"),
            ("cancel_return", "Return reversal"),
            ("transfer", "Transfer"),
            ("cancel_transfer", "Transfer reversal"),
        ],
        compute="_compute_movement",
    )

    @api.depends("event_id")
    def _compute_movement(self):
        for event in self:
            event.movement = event.event_id.split(":")[-1] if event.event_id else False

    _unique_event = models.Constraint("UNIQUE(event_id)", "This CARE event has already been applied.")
    _unique_move = models.Constraint("UNIQUE(move_id)", "A stock move can only belong to one event.")

    @api.depends(
        "company_id.care_base_url",
        "transfer_order_uuid",
        "store_id.location_uuid",
        "store_id.facility_uuid",
        "store_id.location_uuid",
        "dispense_uuid",
        "return_order_uuid",
    )
    def _compute_care_url(self):
        for event in self:
            store = event.store_id
            if event.transfer_order_uuid:
                event.care_dispense_url = False
                event.care_url = event.company_id._care_url(
                    "facility",
                    store.facility_uuid,
                    "locations",
                    store.location_uuid,
                    "inventory",
                    "internal",
                    "dispatch",
                    "deliveries",
                    event.transfer_order_uuid,
                )
                continue
            event.care_dispense_url = event.company_id._care_url(
                "facility", store.facility_uuid, "medication_dispense", "redirect", event.dispense_uuid
            )
            if event.return_order_uuid:
                event.care_url = event.company_id._care_url(
                    "facility",
                    store.facility_uuid,
                    "locations",
                    store.location_uuid,
                    "medication_return",
                    "order",
                    event.return_order_uuid,
                )
            else:
                event.care_url = event.care_dispense_url

    @api.model
    def _apply(self, data):
        if not self.env.user.has_group("stock.group_stock_user"):
            raise AccessError(_("Inventory access required."))
        company = self.env.company
        batch = self.env["care.stock.batch"].search(
            [
                ("company_id", "=", company.id),
                ("product_uuid", "=", str(data.product_id)),
                ("facility_uuid", "=", str(data.facility_id)),
            ]
        )
        store = batch.store_ids.filtered(lambda s: s.location_uuid == str(data.location_id))
        if not store:
            raise CareError("No matching CARE product, location and facility")
        # A concurrent writer must retry with a fresh snapshot, including the event ledger.
        # Updating the mapping row makes PostgreSQL reject stale repeatable-read writers.
        if not batch.try_lock_for_update():
            raise CareError("Stock is being updated. Retry the event")
        if data.destination_id:
            return self._transfer(data, batch, store)
        qty = float(data.quantity)
        dispense = str(data.dispense_id)
        return_order = str(data.return_order_id) if data.return_order_id else False
        existing = self.search([("event_id", "=", data.event_id)])
        if existing:
            if (
                existing.store_id != store
                or existing.batch_id != batch
                or existing.quantity != qty
                or existing.dispense_uuid != dispense
                or (
                    existing.return_order_uuid and return_order and existing.return_order_uuid != return_order
                )
            ):
                raise CareError("The event was already recorded with different details")
            return existing
        # Private API only. The service user has read-only access to mappings and events.
        batch.sudo().write({"last_event": data.event_id})
        batch.flush_recordset()
        source, action = data.event_id.split(":")
        events = self.search([("dispense_uuid", "=", dispense)])
        original = self.browse()
        if action != "dispense":
            history = {event.event_id: event for event in events}
            original = history.get(dispense + ":dispense")
            if (
                not original
                or original.store_id != store
                or original.batch_id != batch
                or dispense + ":cancel" in history
            ):
                raise CareError("Original dispense is missing, cancelled or from another location")
            returned = sum(
                event.quantity
                for key, event in history.items()
                if key.endswith(":return") and key.replace(":return", ":cancel_return") not in history
            )
            if action == "cancel_return":
                original = history.get(source + ":return")
                if not original or original.quantity != qty:
                    raise CareError("Return reversal must match the original return")
                if original.return_order_uuid and return_order and original.return_order_uuid != return_order:
                    raise CareError("Return reversal must match the original CARE order")
                return_order = original.return_order_uuid or return_order
            elif qty + returned > original.quantity or (action == "cancel" and qty != original.quantity):
                raise CareError("Return or cancellation exceeds the outstanding dispense")
        outgoing = action in ("dispense", "cancel_return")
        move = self._move(batch, store, data, outgoing, original.move_id)
        return self.sudo().create(
            {
                "company_id": company.id,
                "event_id": data.event_id,
                "dispense_uuid": dispense,
                "return_order_uuid": return_order,
                "batch_id": batch.id,
                "store_id": store.id,
                "quantity": qty,
                "move_id": move.id,
            }
        )

    @api.model
    def _transfer(self, data, batch, store):
        source, action = data.event_id.split(":")
        destination = self.env["care.stock.location"].search(
            [
                ("company_id", "=", self.env.company.id),
                ("facility_uuid", "=", store.facility_uuid),
                ("location_uuid", "=", str(data.destination_id)),
            ]
        )
        if not destination or destination == store:
            raise CareError("Choose a different CARE store in the same facility")
        values = {
            "company_id": self.env.company.id,
            "store_id": store.id,
            "destination_id": destination.id,
            "batch_id": batch.id,
            "transfer_order_uuid": str(data.order_id),
            "quantity": float(data.quantity),
        }
        previous = self.search([("event_id", "in", [source + ":transfer", source + ":cancel_transfer"])])
        for event in previous:
            if any(
                (event[key].id if key.endswith("_id") else event[key]) != value
                for key, value in values.items()
            ):
                raise CareError("Transfer details do not match the original delivery")
        replay = previous.filtered(lambda event: event.event_id == data.event_id)
        if replay:
            return replay
        if action == "cancel_transfer":
            if not previous or previous.event_id != source + ":transfer":
                raise CareError("The original transfer was not found")
            origin, target = destination, store
        else:
            if previous:
                raise CareError("Transfer has already been reversed")
            origin, target = store, destination
        if not batch._available_for_issue(origin) or not batch._available_for_issue(target):
            raise CareError("Transfer source, destination or batch is unavailable")
        batch.sudo().write({"last_event": data.event_id})
        batch.flush_recordset()
        if destination not in batch.store_ids:
            batch.sudo().write({"store_ids": [Command.link(destination.id)]})
        move = self._move(batch, origin, data, True, previous.move_id, target.location_id)
        return self.sudo().create({**values, "event_id": data.event_id, "move_id": move.id})

    @api.model
    def _move(self, batch, store, data, outgoing, original, destination=None):
        product, lot, location = batch.product_id, batch.lot_id, store.location_id
        if (
            location.usage != "internal"
            or location.company_id != self.env.company
            or not batch._valid_product()
        ):
            raise CareError("Invalid inventory mapping")
        qty = float(data.quantity)
        if product.uom_id.round(qty) != qty:
            raise CareError("The quantity does not match the stock unit")
        if outgoing:
            if not original and not batch._available_for_issue(store):
                raise CareError("Inactive or expired stock cannot be dispensed")
            quants = self.env["stock.quant"].search(
                [
                    ("product_id", "=", product.id),
                    ("location_id", "=", location.id),
                    ("lot_id", "=", lot.id),
                    ("owner_id", "=", False),
                    ("package_id", "=", False),
                ]
            )
            if len(quants.try_lock_for_update(allow_referencing=True)) != len(quants):
                raise CareError("Stock is being updated. Retry the event")
            available = sum(q.quantity - q.reserved_quantity for q in quants)
            if Decimal(str(round(available, 6))) < data.quantity:
                raise CareError("Insufficient unreserved stock in the mapped location and lot")
        customer = self.env.ref("stock.stock_location_customers")
        src, dst = (location, destination or customer) if outgoing else (customer, location)
        values = {
            "company_id": self.env.company.id,
            "product_id": product.id,
            "uom_id": product.uom_id.id,
            "location_id": src.id,
            "location_dest_id": dst.id,
            "picked": True,
        }
        move = self.env["stock.move"].create(
            {
                **values,
                "origin": "CARE " + data.event_id,
                "product_uom_qty": qty,
                "origin_returned_move_id": original.id,
                "move_line_ids": [Command.create({**values, "lot_id": lot.id, "quantity": qty})],
            }
        )
        move._action_done()
        if move.state != "done" or move.quantity != qty:
            raise CareError("Odoo did not complete the exact movement")
        return move


class StockMove(models.Model):
    _inherit = "stock.move"

    # The unique move constraint on the ledger makes this reverse relation zero-or-one.
    care_event_ids = fields.One2many(
        "care.stock.event", "move_id", readonly=True, groups="stock.group_stock_user"
    )
    care_url = fields.Char("CARE order", compute="_compute_care_url", groups="stock.group_stock_user")

    @api.depends("company_id.care_base_url", "care_event_ids.care_url")
    def _compute_care_url(self):
        for move in self:
            move.care_url = move.care_event_ids.care_url


class StockQuant(models.Model):
    _inherit = "stock.quant"

    care_knowledge_uuid = fields.Char(related="product_id.care_knowledge_uuid")

    def action_care_mapping(self):
        """Prepare an explicit link. No change to product identity or stock on click."""
        self.ensure_one()
        self.check_access("read")
        if not self.env.user.has_group("stock.group_stock_manager"):
            raise AccessError(_("An inventory administrator must link products."))
        store = self.env["care.stock.location"].search(
            [
                ("location_id", "=", self.location_id.id),
                ("company_id", "=", self.env.company.id),
            ]
        )
        if self.product_id.care_knowledge_uuid:
            raise ValidationError(
                _("CARE links this product automatically during stock sync. Check the facility and lot.")
            )
        if not store or self.owner_id or self.package_id or self.product_id.tracking == "serial":
            raise ValidationError(_("Choose eligible stock at a mapped dispensing location."))
        batch = self.env["care.stock.batch"].search(
            [
                ("company_id", "=", self.env.company.id),
                ("facility_uuid", "=", store.facility_uuid),
                ("product_id", "=", self.product_id.id),
                ("lot_id", "=", self.lot_id.id),
            ]
        )
        return {
            "type": "ir.actions.act_window",
            "name": _("Link to CARE"),
            "res_model": "care.stock.batch",
            "views": [(self.env.ref("care_inventory.batch_form").id, "form")],
            "res_id": batch.id,
            "context": {
                "default_facility_uuid": store.facility_uuid,
                "default_store_ids": store.ids,
                "default_product_id": self.product_id.id,
                "default_lot_id": self.lot_id.id,
            },
        }
