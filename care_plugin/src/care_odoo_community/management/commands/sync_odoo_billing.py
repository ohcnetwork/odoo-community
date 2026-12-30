from django.core.management.base import BaseCommand, CommandError

from care_odoo_community.billing import flush_billing
from care_odoo_community.settings import plugin_settings


class Command(BaseCommand):
    help = "Retry committed CARE invoices and payments in account order"

    def handle(self, **options):
        if not plugin_settings.CARE_ODOO_BILLING_SYNC:
            raise CommandError("Enable CARE_ODOO_BILLING_SYNC first")
        stats = flush_billing()
        self.stdout.write(f"Sent {stats['sent']}, pending {stats['pending']}")
        if stats["pending"]:
            raise CommandError("Billing events remain pending")
