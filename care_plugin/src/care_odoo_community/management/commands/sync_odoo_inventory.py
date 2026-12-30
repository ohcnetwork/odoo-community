from django.core.management.base import BaseCommand, CommandError

from care_odoo_community.connector.connector import OdooError
from care_odoo_community.inventory.sync import sync_inventory
from care_odoo_community.settings import plugin_settings


class Command(BaseCommand):
    help = "Retry committed CARE stock movements and reconcile dispensing stock with Odoo"

    def handle(self, **options):
        if not plugin_settings.CARE_ODOO_INVENTORY_SYNC:
            raise CommandError("Enable CARE_ODOO_INVENTORY_SYNC before syncing stock")
        try:
            result = sync_inventory()
        except OdooError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(f"Sent {result['sent']} moves and refreshed {result['refreshed']} stock items")
        knowledge, stores = result["knowledge"], result["stores"]
        self.stdout.write(
            f"Published {knowledge['sent']} product definitions, connected {stores['connected']} stores, "
            f"left {stores['skipped']} stores with existing stock or orders unchanged"
        )
        if knowledge["pending"]:
            raise CommandError(f"{knowledge['pending']} product definitions pending. Check base units and permissions")
        if result["pending"]:
            raise CommandError(f"{result['pending']} stock moves still pending")
