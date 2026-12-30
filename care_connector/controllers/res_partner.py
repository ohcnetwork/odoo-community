from odoo import http

from ..authentication.authenticate_user import care_endpoint
from ..pydantic_models.res_partner import PartnerData
from ..resources.res_partner import PartnerUtility


class ResPartner(http.Controller):
    @http.route(
        "/api/add/partner", type="http", auth="public", methods=["POST"], csrf=False, save_session=False
    )
    @care_endpoint(PartnerData, group="base.group_partner_manager")
    def create_update_partner(self, env, data, **kwargs):
        partner = PartnerUtility.get_or_create_partner(env, data)
        return {"partner": {"id": partner.id, "x_care_id": partner.x_care_id}}
