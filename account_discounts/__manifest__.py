{
    "name": "CARE Invoice Discounts",
    "summary": "Group CARE invoice discounts and display totals in the invoice currency",
    "version": "20.0.2.0.0",
    "category": "Accounting",
    "license": "LGPL-3",
    "author": "Open Healthcare Network",
    "website": "https://github.com/ohcnetwork/odoo-community",
    "depends": ["care_connector"],
    "data": [
        "security/ir.access.csv",
        "views/discount_group_views.xml",
        "views/account_move_views.xml",
    ],
    "installable": True,
}
