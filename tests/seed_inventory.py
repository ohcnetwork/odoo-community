"""Run once in the Odoo shell of a fresh livestock test database with care_inventory installed."""

import os

from odoo import Command


def seed_sales_tax(env):
    """Use the test chart's sale tax accounts for the paired cashier check."""
    if env.cr.dbname != "livestock":
        raise ValueError("Use the disposable livestock test database")
    name = "CARE fixture sales tax"
    taxes = env["account.tax"]
    domain = [("company_id", "=", env.company.id), ("type_tax_use", "=", "sale")]
    if not taxes.search([*domain, ("name", "=", name)]):
        template = taxes.search([*domain, ("amount_type", "=", "percent")], limit=1)
        values = {
            "name": name,
            "amount": 10,
            "amount_type": "percent",
            "type_tax_use": "sale",
            "price_include_override": "tax_excluded",
            "include_base_amount": False,
        }
        if template:
            template.copy(values)
        else:
            taxes.create(values)


def seed(env):
    if env.cr.dbname != "livestock" or env["care.stock.location"].search_count([]):
        raise ValueError("Use a fresh livestock test database")
    env["res.users"].with_context(no_reset_password=True).create(
        {
            "name": "CARE inventory test",
            "login": os.environ["CARE_ODOO_USERNAME"],
            "password": os.environ["CARE_ODOO_PASSWORD"],
            "company_id": env.company.id,
            "group_ids": [
                Command.set(
                    [
                        env.ref("base.group_user").id,
                        env.ref("care_connector.group_care_integration").id,
                        env.ref("stock.group_stock_user").id,
                        env.ref("stock.group_production_lot").id,
                    ]
                )
            ],
        }
    )
    product = env["product.product"].create(
        {
            "name": "Test batch",
            "company_id": env.company.id,
            "is_storable": True,
            "tracking": "lot",
        }
    )
    vendor = env["res.partner"].create({"name": "Test vendor", "company_id": env.company.id})
    order = env["purchase.order"].create(
        {
            "partner_id": vendor.id,
            "order_line": [
                Command.create(
                    {
                        "product_id": product.id,
                        "uom_id": product.uom_id.id,
                        "product_qty": 10,
                        "price_unit": 1,
                    }
                )
            ],
        }
    )
    order.button_confirm()
    receipt = order.picking_ids
    receipt.move_ids.quantity = 10
    receipt.move_line_ids.lot_name = "LIVE-001"
    receipt.button_validate()
    if receipt.state != "done" or order.order_line.qty_received != 10:
        raise ValueError("Purchase receipt was not completed")
    location = env["care.stock.location"].create(
        {
            "location_id": receipt.location_dest_id.id,
            "facility_uuid": "610cce26-8f77-4838-9c5e-623559f22708",
            "location_uuid": "432b82c4-c5aa-4732-a39f-297f4647b5e8",
        }
    )
    env["care.stock.batch"].create(
        {
            "facility_uuid": location.facility_uuid,
            "product_id": product.id,
            "lot_id": receipt.move_line_ids.lot_id.id,
            "store_ids": [Command.set(location.ids)],
            "product_uuid": "0da183d0-066b-4a23-ae93-bd6d0493fe44",
        }
    )


if os.getenv("CARE_FIXTURE_TAX_ONLY") != "1":
    seed(env)  # noqa: F821
seed_sales_tax(env)  # noqa: F821
env.cr.commit()  # noqa: F821
