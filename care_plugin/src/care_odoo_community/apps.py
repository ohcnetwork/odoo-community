from django.apps import AppConfig, apps
from django.core.exceptions import ImproperlyConfigured
from django.utils.translation import gettext_lazy as _

PLUGIN_NAME = "care_odoo_community"


class OdooCommunityConfig(AppConfig):
    name = PLUGIN_NAME
    verbose_name = _("Odoo Community")

    def ready(self):
        if apps.is_installed("care_odoo"):
            raise ImproperlyConfigured(
                "Use care_odoo (Odoo Enterprise) or care_odoo_community (Odoo Community), not both: "
                "each would send every bill and payment to Odoo."
            )

        import care_odoo_community.catalog  # noqa: F401
        import care_odoo_community.inventory.knowledge  # noqa: F401
        import care_odoo_community.inventory.signals  # noqa: F401
        import care_odoo_community.signals  # noqa
