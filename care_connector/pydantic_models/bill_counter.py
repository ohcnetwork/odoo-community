from . import CareRequest, Identifier


class BillCounterData(CareRequest):
    x_care_id: Identifier
    cashier_id: Identifier
    counter_name: Identifier
    facility_external_id: Identifier
