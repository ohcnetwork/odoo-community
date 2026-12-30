from odoo import http

from ..authentication.authenticate_user import care_endpoint
from ..pydantic_models import CareRequest


class CareStatus(http.Controller):
    @http.route("/api/care/status", type="http", auth="public", methods=["GET"], save_session=False)
    @care_endpoint(CareRequest)
    def status(self, env, data, **kwargs):
        """Report what this service identity can use without returning business records."""
        has_group = env.user.has_group
        catalog = has_group("product.group_product_manager")
        billing = (
            catalog and has_group("account.group_account_invoice") and has_group("base.group_partner_manager")
        )
        inventory = "care.stock.batch" in env and has_group("stock.group_stock_user")
        company = env.company
        journals = set()
        if billing:
            journals.update(
                env["account.journal"]
                .search([("company_id", "=", company.id), ("x_care_journal_code", "!=", False)])
                .mapped("x_care_journal_code")
            )
        rule = company.care_rounding_id if billing else None
        return {
            "protocol": 1,
            "company": company.name,
            "currency": company.currency_id.name,
            "precision": company.currency_id.decimal_places,
            "invoice_rounding": {
                "step": rule.rounding if rule else company.currency_id.rounding,
                "method": rule.rounding_method if rule else "HALF-UP",
                "configured": not rule or bool(
                    rule.active
                    and rule.strategy == "add_invoice_line"
                    and rule.profit_account_id
                    and rule.loss_account_id
                ),
            },
            "links": bool(company.care_base_url),
            "capabilities": {
                "catalog": catalog,
                "billing": billing,
                "inventory": inventory,
                "automatic_inventory": inventory and "receipt_type_id" in env["care.stock.location"]._fields,
                "transfer_reservations": inventory and hasattr(env["care.stock.event"], "_reserve"),
                "dispense_reservations": inventory and hasattr(env["care.stock.event"], "_reserve_dispense"),
                "staff": "care.workload" in env and has_group("hr.group_hr_user"),
                "cash": "cash.session" in env and billing,
            },
            "cash_module": "cash.session" in env,
            "journals": sorted(journals),
            "mapped_batches": env["care.stock.batch"].search_count(
                [("company_id", "=", company.id), ("suspended", "=", False)]
            )
            if inventory
            else 0,
        }
