"""Runs in the Odoo shell after a line that sets STOCK, from CARE's move_stock_to_odoo export. Safe to run again."""

import base64
import json
import os
from collections import namedtuple
from datetime import datetime, timezone

from odoo import Command

Store = namedtuple("Store", "location_id facility_id name")
stock = json.loads(base64.b64decode(STOCK))  # noqa: F821
company = env.company  # noqa: F821
service = env["res.users"].search([("login", "=", os.environ["CARE_ODOO_USERNAME"])])  # noqa: F821
wanted = {
    line["location_id"]: Store(line["location_id"], line["facility_id"], line["store"])
    for line in stock
}
env["care.stock.location"].with_user(service)._ensure_stores(list(wanted.values()))  # noqa: F821
stores = {
    s.location_uuid: s
    for s in env["care.stock.location"].search([("company_id", "=", company.id)])
}  # noqa: F821
products = {
    p.care_knowledge_uuid: p
    for p in env["product.product"].search(  # noqa: F821
        [
            ("company_id", "=", company.id),
            ("care_knowledge_uuid", "in", [line["knowledge_id"] for line in stock]),
        ]
    )
}
Lot, Batch = env["stock.lot"], env["care.stock.batch"]  # noqa: F821
Quant = env["stock.quant"].with_context(
    inventory_mode=True, inventory_name="Opening stock from CARE"
)  # noqa: F821
counted = Quant.browse()
for line in stock:
    store, product = stores[line["location_id"]], products[line["knowledge_id"]]
    lot = Lot.search(
        [
            ("product_id", "=", product.id),
            ("name", "=", line["lot"]),
            ("company_id", "=", company.id),
        ]
    )
    if not lot:
        lot = Lot.create(
            {"product_id": product.id, "name": line["lot"], "company_id": company.id}
        )
    # Odoo fills in a date when CARE has none, and nobody has checked that one
    expiry = line["expiry"] and datetime.fromisoformat(line["expiry"]).astimezone(
        timezone.utc
    ).replace(tzinfo=None)
    dates = {"expiration_date": expiry or False, "removal_date": expiry or False}
    if any(lot[field] != value for field, value in dates.items()):
        lot.write(dates)
    batch = Batch.search([("product_uuid", "=", line["product_id"])])
    if not batch:
        batch = Batch.create(
            {
                "company_id": company.id,
                "facility_uuid": line["facility_id"],
                "product_uuid": line["product_id"],
                "product_id": product.id,
                "lot_id": lot.id,
                "store_ids": [Command.set(store.ids)],
            }
        )
    elif store not in batch.store_ids:
        batch.write({"store_ids": [Command.link(store.id)]})
    place = [
        ("product_id", "=", product.id),
        ("location_id", "=", store.location_id.id),
        ("lot_id", "=", lot.id),
    ]
    quant = Quant.search(
        [*place, ("owner_id", "=", False), ("package_id", "=", False)], limit=1
    )
    if quant.quantity == line["quantity"]:
        continue
    if quant:
        quant.inventory_quantity = line["quantity"]
    else:
        quant = Quant.create(
            {
                **{field: value for field, _, value in place},
                "inventory_quantity": line["quantity"],
            }
        )
    counted |= quant
counted.action_apply_inventory()
env.cr.commit()  # noqa: F821
print(f"Odoo: {len(stock)} lots in {len(wanted)} stores, {len(counted)} counted")
