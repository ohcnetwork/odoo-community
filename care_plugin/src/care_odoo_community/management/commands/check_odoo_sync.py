"""Read-only check for a paired CARE and Odoo deployment."""

import json
from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Count, Q
from django.utils import timezone

from care_odoo_community.connector.connector import OdooConnector, OdooError
from care_odoo_community.models import BillingEvent, CatalogEntry, KnowledgeEntry, OdooStock, OdooStore, StockMove
from care_odoo_community.settings import plugin_settings


def inspect_sync():
    remote = OdooConnector.call_api("api/care/status", {}, "GET")
    if remote.get("protocol") != 1 or not isinstance(remote.get("capabilities"), dict):
        raise CommandError("Upgrade the Odoo CARE Connector to a compatible version")
    features = {
        "billing": plugin_settings.CARE_ODOO_BILLING_SYNC,
        "catalog": plugin_settings.CARE_ODOO_CATALOG_SYNC,
        "inventory": plugin_settings.CARE_ODOO_INVENTORY_SYNC,
        "cash": plugin_settings.CARE_ODOO_CASH_SESSIONS,
        "staff": plugin_settings.CARE_ODOO_HR_SYNC,
    }
    issues = []
    for name, enabled in features.items():
        if enabled and remote["capabilities"].get(name) is not True:
            issues.append(f"Check Odoo modules and service permissions for {name}")
    if not remote.get("links"):
        issues.append("Set the CARE web address in Odoo Settings for this company")
    if not any(features.values()):
        issues.append("No CARE sync features are enabled")
    if features["billing"]:
        if remote.get("precision") != settings.ACCOUNTING_PRECISION:
            issues.append("Check CARE accounting precision against the Odoo company currency")
        rounding = remote.get("invoice_rounding") or {}
        expected_step = 10.0**-settings.INVOICE_FINAL_AMOUNT_PRECISION
        expected_method = {"RoundingHalfUp": "HALF-UP", "RoundingUp": "UP", "RoundingDown": "DOWN"}.get(
            settings.INVOICE_FINAL_AMOUNT_ROUNDING_METHOD.rsplit(".", 1)[-1]
        )
        if (
            not rounding.get("configured")
            or rounding.get("step") != expected_step
            or not expected_method
            or rounding.get("method") != expected_method
        ):
            issues.append(
                f"Match Odoo CARE invoice rounding to the final invoice precision (step {expected_step:g}) "
                "and rounding method in CARE. Check the rounding line accounts."
            )
        if remote.get("cash_module") and not features["cash"]:
            issues.append("The Odoo cash module requires CARE cash sessions for cash payments")
        for method in ("bank", "cash"):
            if method not in remote.get("journals", []):
                issues.append(f"Configure the CARE {method} journal in this company")

    queues = {}
    for name, model in (
        ("billing", BillingEvent),
        ("catalog", CatalogEntry),
        ("inventory", StockMove),
        ("knowledge", KnowledgeEntry),
    ):
        queue = model.objects.filter(sent_at=None)
        stats = queue.aggregate(pending=Count("pk"), failed=Count("pk", filter=Q(failed_at__isnull=False)))
        queues[name] = stats
        if stats["failed"]:
            issues.append(f"Resolve failed {name} deliveries")
        if stats["pending"] and not features["inventory" if name == "knowledge" else name]:
            issues.append(f"The disabled {name} queue still contains pending changes")

    stale = 0
    if features["inventory"]:
        if remote["capabilities"].get("automatic_inventory") is not True:
            issues.append("Upgrade CARE Connector and Pharmacy Inventory for automatic batches and transfers")
        if remote["capabilities"].get("transfer_reservations") is not True:
            issues.append("Upgrade CARE Connector and Pharmacy Inventory for immediate transfer reservations")
        if remote["capabilities"].get("dispense_reservations") is not True:
            issues.append("Upgrade CARE Connector and Pharmacy Inventory for immediate dispensing reservations")
        if StockMove.objects.filter(action=StockMove.Action.HOLD_DISPENSE, stock__synced_at=None).exists():
            issues.append("Reconcile prepared dispenses with missing or inconsistent Odoo reservations")
        if StockMove.objects.filter(action=StockMove.Action.RESERVE, stock__synced_at=None).exists():
            issues.append("Reconcile open CARE transfers with missing or inconsistent Odoo reservations")
        cutoff = timezone.now() - timedelta(seconds=plugin_settings.CARE_ODOO_STOCK_MAX_AGE_SECONDS)
        # A null timestamp represents an intentionally retired mapping.
        stale = OdooStock.objects.filter(synced_at__lt=cutoff).count()
        if not remote.get("mapped_batches"):
            if not OdooStore.objects.exists():
                issues.append("Run sync_odoo_inventory and check eligible CARE stores")
        elif not OdooStock.objects.filter(synced_at__isnull=False).exists():
            issues.append("Run sync_odoo_inventory for the initial stock snapshot")
        if stale:
            issues.append("Refresh stale dispensing stock and check Celery Beat")
    return {
        "company": remote.get("company"),
        "currency": remote.get("currency"),
        "links": bool(remote.get("links")),
        "enabled": [key for key, enabled in features.items() if enabled],
        "queues": queues,
        "stale_stock_items": stale,
        "issues": issues,
    }


class Command(BaseCommand):
    help = "Check the Odoo service connection, permissions, CARE links and queue health"

    def add_arguments(self, parser):
        parser.add_argument("--json", action="store_true", help="Print aggregate results as JSON")

    def handle(self, **options):
        try:
            result = inspect_sync()
        except OdooError as exc:
            raise CommandError(
                "Odoo connection failed. Check the database, credentials and connector version."
            ) from exc
        if options["json"]:
            self.stdout.write(json.dumps(result))
        else:
            self.stdout.write(f"Odoo company {result['company']} ({result['currency']})")
            self.stdout.write("Enabled " + ", ".join(result["enabled"]))
            self.stdout.write("CARE links " + ("configured" if result["links"] else "missing"))
            for name, stats in result["queues"].items():
                self.stdout.write(f"{name.capitalize()} — {stats['pending']} pending, {stats['failed']} failed")
            self.stdout.write(f"Stale inventory items {result['stale_stock_items']}")
            for issue in result["issues"]:
                self.stdout.write(self.style.WARNING(issue))
        if result["issues"]:
            raise CommandError(f"{len(result['issues'])} integration checks need attention")
