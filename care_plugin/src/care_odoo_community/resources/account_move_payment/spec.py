from decimal import Decimal
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel

from care_odoo_community.resources.res_partner.spec import PartnerData


class JournalType(StrEnum):
    cash = "cash"
    bank = "bank"
    card = "card"
    debit = "debit"
    upi = "upi"


class BillCounterData(BaseModel):
    x_care_id: str
    cashier_id: str
    counter_name: str
    facility_external_id: str


class AccountMovePaymentApiRequest(BaseModel):
    facility_id: str
    account_id: str
    x_care_id: str
    journal_x_care_id: str | None
    amount: Decimal
    journal_input: JournalType
    payment_date: str
    payment_mode: Literal["send", "receive"]
    partner_data: PartnerData
    counter_data: BillCounterData | None
    bank_reference: str | None
