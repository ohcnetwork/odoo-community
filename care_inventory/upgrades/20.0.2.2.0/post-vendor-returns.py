"""Repair generated receipt operations even if CARE never resends existing stores."""

from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {"active_test": False})
    stores = env["care.stock.location"].search([("receipt_type_id", "!=", False)])
    stores._set_missing_vendor_return_types()
