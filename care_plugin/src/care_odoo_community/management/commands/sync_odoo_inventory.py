from django.core.management.base import BaseCommand, CommandError

from care_odoo_community.connector.connector import OdooError
from care_odoo_community.inventory.sync import reconcile
from care_odoo_community.settings import plugin_settings


class Command(BaseCommand):
    help = "Retry committed CARE stock movements and reconcile dispensing stock with Odoo"

    def handle(self, **options):
        if not plugin_settings.CARE_ODOO_INVENTORY_SYNC:
            raise CommandError("Enable CARE_ODOO_INVENTORY_SYNC before syncing stock")
        try:
            result = reconcile()
        except OdooError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(f"Sent {result['sent']} moves and refreshed {result['refreshed']} stock items")
        if result["pending"]:
            raise CommandError(f"{result['pending']} stock moves still pending")
