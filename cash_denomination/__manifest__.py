{
    "name": "CARE Cash Sessions",
    "summary": "Manage cashier sessions, handovers and outstanding balances in CARE and Odoo",
    "category": "Accounting",
    "author": "Open Healthcare Network",
    "website": "https://github.com/ohcnetwork/odoo-community",
    "license": "LGPL-3",
    "version": "20.0.2.0.0",
    "depends": ["care_connector"],
    "data": [
        "security/ir.access.csv",
        "views/cash_transfer_views.xml",
        "views/cash_session_views.xml",
        "views/res_company_views.xml",
        "views/account_payment_views.xml",
    ],
    "installable": True,
}
