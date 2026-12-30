from enum import Enum

from pydantic import BaseModel


class PartnerType(str, Enum):
    person = "person"
    company = "company"


class PartnerData(BaseModel):
    name: str
    x_care_id: str
    partner_type: PartnerType
    email: str | None = None
    phone: str | None = None
    state: str | None = None
    country_code: str | None = None
    ref: str | None = None

    @classmethod
    def patient(cls, patient):
        from care_odoo_community.settings import plugin_settings

        config = plugin_settings.CARE_PATIENT_OFFICIAL_IDENTIFIER
        ref = None
        if config:
            ref = next(
                (item["value"] for item in patient.instance_identifiers or [] if str(item.get("config")) == config),
                None,
            )
        # CARE permits an unidentified patient. Keep distinct UUIDs even without a name.
        return cls(
            name=patient.name.strip() or f"CARE patient {patient.external_id}",
            x_care_id=str(patient.external_id),
            partner_type=PartnerType.person,
            ref=ref,
        )
