import os
import re
from uuid import UUID

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.signals import setting_changed
from django.dispatch import receiver

from care_odoo_community.apps import PLUGIN_NAME

DEFAULTS = {
    "CARE_ODOO_HOST": "",
    "CARE_ODOO_PORT": "",
    "CARE_ODOO_PROTOCOL": "https",
    "CARE_ODOO_DATABASE": "",
    "CARE_ODOO_USERNAME": "",
    "CARE_ODOO_PASSWORD": "",
    "CARE_PATIENT_OFFICIAL_IDENTIFIER": "",
    "CARE_ODOO_PAIRED": False,
    "CARE_ODOO_BILLING_SYNC": False,
    "CARE_ODOO_CATALOG_SYNC": False,
    "CARE_ODOO_HR_SYNC": False,
    "CARE_ODOO_CASH_SESSIONS": False,
    "CARE_ODOO_INVENTORY_SYNC": False,
    "CARE_ODOO_STOCK_MAX_AGE_SECONDS": 300,
    "CARE_ODOO_REQUIRE_PRESCRIPTION": True,
    "CARE_ODOO_NONPRESCRIPTION_KNOWLEDGE_IDS": "",
    "CARE_ODOO_SEPARATE_TRANSFER_STAFF": True,
}
REQUIRED_SETTINGS = ("CARE_ODOO_HOST", "CARE_ODOO_DATABASE", "CARE_ODOO_USERNAME", "CARE_ODOO_PASSWORD")


class PluginSettings:
    def __init__(self):
        self.validate()

    def __getattr__(self, name):
        if name not in DEFAULTS:
            raise AttributeError(name)
        config = getattr(settings, "PLUGIN_CONFIGS", {}).get(PLUGIN_NAME, {})
        default = DEFAULTS[name]
        if name in {"CARE_ODOO_INVENTORY_SYNC", "CARE_ODOO_BILLING_SYNC", "CARE_ODOO_CATALOG_SYNC"}:
            default = self.CARE_ODOO_PAIRED
        value = config.get(name, os.getenv(name, default))
        if isinstance(default, bool):
            flag = str(value).lower()
            if flag not in {"true", "false", "1", "0"}:
                raise ImproperlyConfigured(f"Use true or false for {name}")
            return flag in {"true", "1"}
        if isinstance(default, int):
            if not str(value).isdecimal() or int(value) < 1:
                raise ImproperlyConfigured(f"Use a positive integer for {name}")
            return int(value)
        return str(value) if value is not None else ""

    def validate(self):
        for name in REQUIRED_SETTINGS:
            if not getattr(self, name):
                raise ImproperlyConfigured(f"Set {name} in the environment or {PLUGIN_NAME} config")
        if not re.fullmatch(r"[a-zA-Z0-9_.-]+", self.CARE_ODOO_HOST):
            raise ImproperlyConfigured("CARE_ODOO_HOST must be a hostname without a port or path")
        if self.CARE_ODOO_PROTOCOL not in {"http", "https"}:
            raise ImproperlyConfigured("Use https for CARE_ODOO_PROTOCOL or http for local development")
        if self.CARE_ODOO_PORT and not (self.CARE_ODOO_PORT.isdecimal() and 1 <= int(self.CARE_ODOO_PORT) <= 65535):
            raise ImproperlyConfigured("Invalid CARE_ODOO_PORT")
        for name, default in DEFAULTS.items():
            if isinstance(default, bool):
                getattr(self, name)
        if self.CARE_ODOO_CASH_SESSIONS and not self.CARE_ODOO_BILLING_SYNC:
            raise ImproperlyConfigured("CARE_ODOO_CASH_SESSIONS requires CARE_ODOO_BILLING_SYNC")
        if self.CARE_ODOO_INVENTORY_SYNC:
            _ = self.CARE_ODOO_STOCK_MAX_AGE_SECONDS
            try:
                for value in self.CARE_ODOO_NONPRESCRIPTION_KNOWLEDGE_IDS.split(","):
                    if value.strip():
                        UUID(value.strip())
            except ValueError as exc:
                raise ImproperlyConfigured(
                    "Use comma-separated Product Knowledge UUIDs for nonprescription items"
                ) from exc

    def reload(self):
        for name in DEFAULTS:
            self.__dict__.pop(name, None)


plugin_settings = PluginSettings()


@receiver(setting_changed)
def reload_plugin_settings(*args, **kwargs):
    if kwargs["setting"] == "PLUGIN_CONFIGS":
        plugin_settings.reload()
