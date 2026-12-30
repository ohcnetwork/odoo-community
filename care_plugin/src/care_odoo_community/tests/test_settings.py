from unittest.mock import patch

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, override_settings

from care_odoo_community.settings import PLUGIN_NAME, PluginSettings, plugin_settings


class ConfigurationTests(SimpleTestCase):
    def test_string_false_is_not_enabled(self):
        with override_settings(PLUGIN_CONFIGS={PLUGIN_NAME: {"CARE_ODOO_INVENTORY_SYNC": "false"}}):
            self.assertIs(plugin_settings.CARE_ODOO_INVENTORY_SYNC, False)

    def test_host_cannot_contain_credentials_or_a_path(self):
        with patch.dict("os.environ", CARE_ODOO_HOST="user@example.org/path"):
            with override_settings(PLUGIN_CONFIGS={}):
                with self.assertRaisesMessage(ImproperlyConfigured, "CARE_ODOO_HOST"):
                    PluginSettings()

    def test_reject_invalid_feature_flag(self):
        with override_settings(PLUGIN_CONFIGS={PLUGIN_NAME: {"CARE_ODOO_BILLING_SYNC": "sometimes"}}):
            with self.assertRaises(ImproperlyConfigured):
                _ = plugin_settings.CARE_ODOO_BILLING_SYNC

    def test_cash_session_requires_billing(self):
        config = {"CARE_ODOO_BILLING_SYNC": False, "CARE_ODOO_CASH_SESSIONS": True}
        with override_settings(PLUGIN_CONFIGS={PLUGIN_NAME: config}):
            with self.assertRaisesMessage(ImproperlyConfigured, "requires CARE_ODOO_BILLING_SYNC"):
                PluginSettings()

    def test_paired_mode_defaults_and_overrides(self):
        with patch.dict("os.environ", clear=True):
            with override_settings(PLUGIN_CONFIGS={PLUGIN_NAME: {"CARE_ODOO_PAIRED": "true"}}):
                self.assertTrue(plugin_settings.CARE_ODOO_BILLING_SYNC)
                self.assertTrue(plugin_settings.CARE_ODOO_CATALOG_SYNC)
                self.assertTrue(plugin_settings.CARE_ODOO_INVENTORY_SYNC)
                self.assertFalse(plugin_settings.CARE_ODOO_HR_SYNC)
                self.assertFalse(plugin_settings.CARE_ODOO_CASH_SESSIONS)
            with patch.dict("os.environ", CARE_ODOO_PAIRED="1", CARE_ODOO_BILLING_SYNC="0"):
                with override_settings(PLUGIN_CONFIGS={PLUGIN_NAME: {"CARE_ODOO_CATALOG_SYNC": False}}):
                    self.assertFalse(plugin_settings.CARE_ODOO_BILLING_SYNC)
                    self.assertFalse(plugin_settings.CARE_ODOO_CATALOG_SYNC)
                    self.assertTrue(plugin_settings.CARE_ODOO_INVENTORY_SYNC)

    def test_clinical_controls_default_on_and_exception_list_uses_uuids(self):
        with patch.dict(
            "os.environ", CARE_ODOO_INVENTORY_SYNC="true", CARE_ODOO_NONPRESCRIPTION_KNOWLEDGE_IDS="not-a-uuid"
        ):
            with override_settings(PLUGIN_CONFIGS={}):
                with self.assertRaisesMessage(ImproperlyConfigured, "Product Knowledge UUIDs"):
                    PluginSettings()
        with patch.dict("os.environ", clear=True), override_settings(PLUGIN_CONFIGS={}):
            self.assertTrue(plugin_settings.CARE_ODOO_REQUIRE_PRESCRIPTION)
            self.assertTrue(plugin_settings.CARE_ODOO_SEPARATE_TRANSFER_STAFF)
