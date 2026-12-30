{
    "name": "CARE Pharmacy Inventory",
    "summary": "Sync CARE Product Knowledge, receive lots and track transfers, dispenses and returns",
    "version": "20.0.2.1.0",
    "category": "Inventory/Inventory",
    "author": "Open Healthcare Network",
    "website": "https://github.com/ohcnetwork/odoo-community",
    "license": "LGPL-3",
    "images": ["static/description/lot.png", "static/description/return.png"],
    "depends": ["care_connector", "purchase_stock", "product_expiry"],
    "data": ["security/ir.access.csv", "views/inventory.xml", "views/knowledge.xml"],
    "application": True,
    "installable": True,
}
