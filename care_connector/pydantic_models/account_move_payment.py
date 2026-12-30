from datetime import date
from typing import Literal
from uuid import UUID

from pydantic import Field

from . import CareRequest, Identifier
from .bill_counter import BillCounterData
from .res_partner import PartnerData


class AccountMovePaymentApiRequest(CareRequest):
    facility_id: UUID | None = None
    account_id: UUID | None = None
    x_care_id: Identifier
    journal_x_care_id: Identifier | None = None
    amount: float = Field(gt=0)
    journal_input: Identifier
    payment_date: date
    payment_mode: Literal["send", "receive"]
    partner_data: PartnerData
    customer_type: Literal["customer"] = "customer"
    counter_data: BillCounterData | None = None
    bank_reference: str | None = None


class AccountPaymentCancelApiRequest(CareRequest):
    x_care_id: Identifier
    reason: str | None = None
