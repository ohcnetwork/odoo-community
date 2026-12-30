from django.core.management.base import BaseCommand, CommandError

from care_odoo_community.connector.connector import OdooError
from care_odoo_community.inventory.knowledge import sync_knowledge


class Command(BaseCommand):
    help = "Backfill CARE Product Knowledge and retry pending changes in Odoo"

    def handle(self, **options):
        try:
            result = sync_knowledge()
        except OdooError as exc:
            raise CommandError(str(exc)) from exc
        if result is None:
            raise CommandError("Enable CARE_ODOO_INVENTORY_SYNC before syncing Product Knowledge")
        self.stdout.write(f"Sent {result['sent']} Product Knowledge records")
        if result["pending"]:
            raise CommandError(f"{result['pending']} Product Knowledge records still pending")
