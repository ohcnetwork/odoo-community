from typing import Literal

from . import CareRequest, Identifier


class PartnerData(CareRequest):
    name: Identifier
    x_care_id: Identifier
    partner_type: Literal["person", "company"]
    email: str | None = None
    phone: str | None = None
    ref: str | None = None
    street: str | None = None
    street2: str | None = None
    city: str | None = None
    zip: str | None = None
    state: str | None = None
    country_code: str | None = None
    pan: str | None = None
    status: Literal["active", "retired", "draft"] | None = None
