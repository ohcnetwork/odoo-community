from care.emr.models.organization import Organization

from care_odoo_community.connector.connector import OdooConnector
from care_odoo_community.resources.res_partner.spec import PartnerData, PartnerType


class OdooPartnerResource:
    def sync_partner_to_odoo_api(self, organization: Organization) -> int | None:
        """
        Synchronize an organization to Odoo as a partner.

        Args:
            organization: Organization instance

        Returns:
            Odoo partner ID if successful, None otherwise
        """
        # Extract contact information from metadata
        metadata = organization.metadata or {}
        email = metadata.get("email", "")
        phone = metadata.get("phone", "")

        data = PartnerData(
            name=organization.name,
            x_care_id=str(organization.external_id),
            email=email,
            phone=phone,
            state=metadata.get("state"),
            country_code=metadata.get("country_code"),
            partner_type=PartnerType.company,
        ).model_dump(mode="json", exclude_none=True)

        response = OdooConnector.call_api("api/add/partner", data)
        return response.get("partner", {}).get("id")
