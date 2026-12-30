from ..authentication.authenticate_user import CareError
from .common import by_care_id


class PartnerUtility:
    @classmethod
    def get_or_create_partner(cls, env, data):
        partner = by_care_id(env, "res.partner", data.x_care_id)
        is_company = data.partner_type == "company"
        if partner and (partner.user_ids or partner.is_company != is_company):
            raise CareError("The CARE ID is linked to an incompatible partner")
        vals = {
            "name": data.name,
            "is_company": is_company,
            **env["res.partner"]._care_local_values(data),
        }
        for field in ("email", "phone", "street", "street2", "city", "zip", "ref"):
            if value := getattr(data, field):
                vals[field] = value

        if data.country_code:
            country = env["res.country"].search([("code", "=", data.country_code.upper())], limit=1)
            if not country:
                raise CareError("Unknown country code")
            vals.update(country_id=country.id, state_id=False)
            if data.state:
                state = env["res.country.state"].search(
                    [
                        ("country_id", "=", country.id),
                        "|",
                        ("code", "=", data.state),
                        ("name", "=", data.state),
                    ],
                    limit=2,
                )
                if len(state) != 1:
                    raise CareError("Unknown or ambiguous state in this country")
                vals["state_id"] = state.id
        if data.status:
            vals["active"] = data.status != "retired"
        if partner:
            partner.write(vals)
            return partner
        return env["res.partner"].create(
            {
                **vals,
                "company_id": env.company.id,
                "x_care_id": data.x_care_id,
            }
        )
