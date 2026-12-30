from typing import Literal

from pydantic import Field, PositiveInt

from . import CareRequest, Identifier


class FacilityRequest(CareRequest):
    facility_external_id: Identifier


class SessionRequest(FacilityRequest):
    external_user_id: Identifier
    counter_x_care_id: Identifier


class OpenSessionRequest(SessionRequest):
    external_user_name: Identifier
    opening_balance: float = Field(default=0, ge=0)


class CloseSessionRequest(SessionRequest):
    closed_by_ext_id: Identifier
    closed_by_name: Identifier


class SessionListRequest(FacilityRequest):
    external_user_id: Identifier
    counter_x_care_id: Identifier | None = None
    status: Literal["open", "closed"] | None = None
    limit: int = Field(default=50, ge=1, le=100)
    offset: int = Field(default=0, ge=0)


class CreateTransferRequest(FacilityRequest):
    from_user_id: Identifier
    from_counter_x_care_id: Identifier
    to_session_id: PositiveInt
    amount: float = Field(gt=0)
    created_by_ext_id: Identifier
    created_by_name: Identifier
    denominations: dict[str, int] | None = None


class ResolveTransferRequest(FacilityRequest):
    counter_x_care_id: Identifier
    session_id: PositiveInt
    resolved_by_ext_id: Identifier
    resolved_by_name: Identifier
    reason: str | None = None


class CancelTransferRequest(FacilityRequest):
    counter_x_care_id: Identifier
    cancelled_by_ext_id: Identifier
    cancelled_by_name: Identifier
    reason: str | None = None


class TransferListRequest(FacilityRequest):
    external_user_id: Identifier
    counter_x_care_id: Identifier | None = None
    from_session_id: PositiveInt | None = None
    to_session_id: PositiveInt | None = None
    status: Literal["pending", "accepted", "rejected", "cancelled"] | None = None
    limit: int = Field(default=50, ge=1, le=100)
    offset: int = Field(default=0, ge=0)
