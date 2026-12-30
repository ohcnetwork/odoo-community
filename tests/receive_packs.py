"""Odoo shell fixture used by the local CARE HTTP test."""

from datetime import timedelta

from odoo import Command, fields


def receive(env):
    if env.cr.dbname != "careverified":
        raise ValueError("The automatic receipt test requires a disposable careverified database")
    knowledge = "c08ae2b6-504e-4163-bfbc-8135da97cd94"
    product = env["product.product"].search([("care_knowledge_uuid", "=", knowledge)])
    product.ensure_one()
    store = env["care.stock.location"].search([("location_uuid", "=", "07cc5230-5308-4d3d-8169-2aa6704c7770")])
    store.ensure_one()
    assert store.receipt_type_id.default_location_dest_id == store.location_id
    lot = env["stock.lot"].search([("product_id", "=", product.id), ("name", "=", "RX-BOX-1")])
    if not lot:
        lot = env["stock.lot"].create(
            {
                "name": "RX-BOX-1",
                "product_id": product.id,
                "company_id": env.company.id,
                "expiration_date": fields.Datetime.now() + timedelta(days=100),
            }
        )
        strip = env["uom.uom"].create(
            {"name": "Strip of 10", "relative_uom_id": product.uom_id.id, "relative_factor": 10}
        )
        product.uom_ids = [Command.link(strip.id)]
        vendor = env["res.partner"].create({"name": "Supply example"})
        order = env["purchase.order"].create(
            {
                "partner_id": vendor.id,
                "picking_type_id": store.receipt_type_id.id,
                "order_line": [
                    Command.create(
                        {"product_id": product.id, "product_qty": 2, "uom_id": strip.id, "price_unit": 28}
                    )
                ],
            }
        )
        if strip not in order.order_line.allowed_uom_ids:
            raise ValueError("Enable Units of Measure and Packagings in Inventory")
        order.button_confirm()
        move = order.picking_ids.move_ids
        if not move.move_line_ids:
            move.quantity = move.product_uom_qty
        move.move_line_ids.lot_id = lot
        move.picked = True
        order.picking_ids.button_validate()
        if order.order_line.qty_received != 2 or move.state != "done":
            raise ValueError("Odoo did not validate the purchase receipt")
        env.cr.commit()


receive(env)  # noqa: F821
