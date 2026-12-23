{
    "name": "Care: Account Discounts",
    "summary": "Track discount groups on invoices using native Odoo discounts",
    "version": "20.0.1.0.0",
    "category": "Accounting",
    "license": "LGPL-3",
    "author": "Custom",
    "depends": ["account"],
    "data": [
        "views/discount_group_views.xml",
        "views/account_move_views.xml",
        "security/ir.access.csv",
    ],
    "installable": True,
}
