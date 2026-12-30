from datetime import date
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import Field, field_serializer

from . import CareRequest, Identifier
from .bill_counter import BillCounterData
from .res_partner import PartnerData


class AccountMovePaymentApiRequest(CareRequest):
    facility_id: UUID | None = None
    account_id: UUID | None = None
    x_care_id: Identifier
    journal_x_care_id: Identifier | None = None
    amount: Decimal = Field(gt=0, max_digits=20, decimal_places=6)
    journal_input: Identifier
    payment_date: date
    payment_mode: Literal["send", "receive"]
    partner_data: PartnerData
    customer_type: Literal["customer"] = "customer"
    counter_data: BillCounterData | None = None
    bank_reference: str | None = None

    @field_serializer("amount", when_used="json")
    def serialize_amount(self, value: Decimal) -> float:
        # Keep previously acknowledged payment fingerprints byte-for-byte compatible.
        return float(value)


class AccountPaymentCancelApiRequest(CareRequest):
    x_care_id: Identifier
    reason: str | None = None
