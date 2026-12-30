{
    "name": "CARE Pharmacy Inventory",
    "summary": "Supply CARE dispensing locations from Odoo receipts and record each issue and return",
    "version": "20.0.1.1.0",
    "category": "Inventory/Inventory",
    "author": "Open Healthcare Network",
    "website": "https://github.com/ohcnetwork/odoo-community",
    "license": "LGPL-3",
    "images": ["static/description/lot.png", "static/description/return.png"],
    "depends": ["care_connector", "purchase_stock", "product_expiry"],
    "data": ["security/ir.access.csv", "views/inventory.xml"],
    "application": True,
    "installable": True,
}
