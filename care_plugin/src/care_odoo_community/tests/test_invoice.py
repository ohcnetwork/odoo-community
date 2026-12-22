from unittest import mock

from care.emr.models.account import Account
from care.emr.models.invoice import Invoice
from care.utils.tests.base import CareAPITestBase
from model_bakery import baker

from care_odoo_community.connector.connector import OdooConnector
from care_odoo_community.resources.account_move.invoice import OdooInvoiceResource


class InvoiceTests(CareAPITestBase):
    @mock.patch.object(OdooConnector, "call_api", return_value={"user": {"id": 1}})
    def test_counting_a_printed_copy_sends_nothing(self, call_api):
        facility = self.create_facility(user=self.create_super_user())
        patient = self.create_patient()
        account = baker.make(Account, facility=facility, patient=patient)
        with mock.patch.object(OdooInvoiceResource, "sync_invoice_to_odoo_api") as sync:
            invoice = baker.make(Invoice, facility=facility, patient=patient, account=account, status="issued")
            sync.assert_called_once()
            sync.reset_mock()
            invoice.meta["print_history"] = [{"user": 1}]
            invoice.save(update_fields=["meta"])
            sync.assert_not_called()
