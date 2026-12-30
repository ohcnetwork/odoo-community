import json
from io import StringIO
from unittest.mock import patch
from uuid import uuid4

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone

from care_odoo_community.connector.connector import OdooConnectionError, OdooConnector
from care_odoo_community.models import BillingEvent
from care_odoo_community.settings import PLUGIN_NAME

CONFIG = {
    PLUGIN_NAME: {
        "CARE_ODOO_BILLING_SYNC": True,
        "CARE_ODOO_CATALOG_SYNC": True,
        "CARE_ODOO_INVENTORY_SYNC": False,
        "CARE_ODOO_CASH_SESSIONS": False,
        "CARE_ODOO_HR_SYNC": False,
    }
}


@override_settings(
    PLUGIN_CONFIGS=CONFIG,
    ACCOUNTING_PRECISION=2,
    INVOICE_FINAL_AMOUNT_PRECISION=0,
    INVOICE_FINAL_AMOUNT_ROUNDING_METHOD="care.utils.rounding.RoundingHalfUp",
)
@patch.object(OdooConnector, "call_api")
class SyncCheckTests(TestCase):
    def test_check_is_read_only(self, api):
        api.return_value = {
            "protocol": 1,
            "capabilities": {"billing": True, "catalog": True},
            "links": True,
            "company": "Example",
            "currency": "USD",
            "precision": 2,
            "invoice_rounding": {"configured": True, "method": "HALF-UP", "step": 1.0},
            "journals": ["bank", "cash"],
        }
        out = StringIO()
        call_command("check_odoo_sync", "--json", stdout=out)
        api.assert_called_once_with("api/care/status", {}, "GET")
        data = json.loads(out.getvalue())
        self.assertEqual(data["issues"], [])
        self.assertEqual(data["enabled"], ["billing", "catalog"])

        api.return_value["invoice_rounding"]["step"] = 0.01
        mismatch = StringIO()
        with self.assertRaises(CommandError):
            call_command("check_odoo_sync", "--json", stdout=mismatch)
        self.assertIn("invoice rounding", mismatch.getvalue())

    def test_failed_checks_exit_nonzero_without_document_payloads(self, api):
        api.return_value = {"protocol": 1, "capabilities": {}, "precision": 3}
        BillingEvent.objects.create(
            operation="invoice",
            document_id=uuid4(),
            account_id=uuid4(),
            failed_at=timezone.now(),
            payload={"name": "private"},
        )
        out = StringIO()
        with self.assertRaises(CommandError):
            call_command("check_odoo_sync", "--json", stdout=out)
        self.assertNotIn("private", out.getvalue())
        data = json.loads(out.getvalue())
        self.assertEqual(data["queues"]["billing"], {"pending": 1, "failed": 1})
        self.assertTrue(any("precision" in s for s in data["issues"]))
        self.assertTrue(any("web address" in s for s in data["issues"]))

    def test_unavailable(self, api):
        api.side_effect = OdooConnectionError("private")
        with self.assertRaisesMessage(CommandError, "Odoo connection failed"):
            call_command("check_odoo_sync")
