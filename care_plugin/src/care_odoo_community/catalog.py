"""Replicate the current CARE service catalog independently of frozen invoice snapshots."""

import logging
from functools import partial

from care.emr.models.charge_item_definition import ChargeItemDefinition
from care.emr.models.resource_category import ResourceCategory
from care.emr.resources.resource_category.spec import ResourceCategoryResourceTypeOptions
from celery import current_app, shared_task
from django.db import transaction
from django.db.models import F
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver
from django.utils import timezone
from pydantic import ValidationError

from care_odoo_community.connector.connector import OdooError
from care_odoo_community.models import CatalogEntry
from care_odoo_community.resources.product_category.category import OdooCategoryResource, send_record
from care_odoo_community.resources.product_category.spec import CategoryData
from care_odoo_community.resources.product_product.resource import OdooProductProductResource
from care_odoo_community.settings import plugin_settings

logger = logging.getLogger(__name__)
Kind = CatalogEntry.Kind
SERVICE_CATEGORY = ResourceCategoryResourceTypeOptions.charge_item_definition.value
TRACKED = {
    ChargeItemDefinition: {"title", "slug", "category", "category_id", "price_components", "status", "deleted"},
    ResourceCategory: {"title", "slug", "parent", "parent_id", "resource_type", "deleted"},
}


def _queue(obj, *, retire=False):
    """Advance the source revision even on partial saves which don't touch modified_date."""
    kind = Kind.CATEGORY if isinstance(obj, ResourceCategory) else Kind.SERVICE
    title = obj.title if retire else ""
    entry, created = CatalogEntry.objects.get_or_create(
        kind=kind, source_id=obj.external_id, defaults={"retired_title": title}
    )
    if not created:
        CatalogEntry.objects.filter(pk=entry.pk).update(
            revision=F("revision") + 1, sent_at=None, failed_at=None, retired_title=title
        )
    return entry.pk


@receiver([post_save, post_delete], sender=ResourceCategory)
@receiver([post_save, post_delete], sender=ChargeItemDefinition)
def queue_catalog_change(sender, instance, signal, raw=False, update_fields=None, **kwargs):
    if raw or not plugin_settings.CARE_ODOO_CATALOG_SYNC:
        return
    if update_fields and not TRACKED[sender].intersection(update_fields):
        return
    retire = signal is post_delete
    if sender is ResourceCategory and instance.resource_type != SERVICE_CATEGORY:
        # A service category can change type. Withdraw its old link without importing another catalog.
        if not CatalogEntry.objects.filter(kind=Kind.CATEGORY, source_id=instance.external_id).exists():
            return
        retire = True
    pk = _queue(instance, retire=retire)
    transaction.on_commit(partial(send_catalog.delay, pk), robust=True)


def _ensure_category(category, facility_id, ancestors):
    if category is None:
        return
    if category.facility_id != facility_id or category.resource_type != SERVICE_CATEGORY:
        raise OdooError("Use a service category from this facility")
    if category.external_id in ancestors:
        raise OdooError("A service category cannot be its own ancestor")
    dependency, _ = CatalogEntry.objects.get_or_create(kind=Kind.CATEGORY, source_id=category.external_id)
    if not dependency.sent_at and not _deliver(dependency, ancestors):
        raise OdooError("The parent category changed during delivery")


def _send(entry, ancestors):
    if entry.retired_title:
        # A hard delete has no source row left to load. Odoo preserves the historical record.
        identity = {"x_care_id": str(entry.source_id), "source_revision": entry.revision}
        if entry.kind == Kind.CATEGORY:
            return send_record("category", dict(identity, category_name=entry.retired_title, retired=True))
        return send_record(
            "product",
            dict(
                identity,
                product_name=entry.retired_title,
                status="retired",
                category=CategoryData.of(None).model_dump(),
            ),
        )

    # The default CARE manager excludes soft deletes. They must archive the linked product too.
    if entry.kind == Kind.CATEGORY:
        category = (
            ResourceCategory._base_manager.select_related("facility", "parent")
            .filter(external_id=entry.source_id, resource_type=SERVICE_CATEGORY)
            .first()
        )
        if not category:
            raise OdooError("Missing CARE service category")
        if not category.deleted:
            _ensure_category(category.parent, category.facility_id, ancestors | {entry.source_id})
        return OdooCategoryResource().sync_category_to_odoo_api(category, entry.revision)

    definition = (
        ChargeItemDefinition._base_manager.select_related("facility", "category", "category__parent")
        .filter(external_id=entry.source_id)
        .first()
    )
    if not definition:
        raise OdooError("Missing CARE service definition")
    if not definition.deleted and definition.status == "active":
        _ensure_category(definition.category, definition.facility_id, ancestors)
    return OdooProductProductResource().sync_product_to_odoo_api(definition, entry.revision)


def _deliver(entry, ancestors=frozenset()):
    pending = CatalogEntry.objects.filter(pk=entry.pk, revision=entry.revision, sent_at=None)
    try:
        odoo_id = _send(entry, ancestors)
    except (OdooError, ValidationError) as exc:
        pending.update(failed_at=timezone.now())
        logger.error("CARE catalog entry %d remains pending (%s)", entry.pk, type(exc).__name__)
        raise
    # An acknowledgement must not clear a newer change committed while the request was in flight.
    if pending.update(odoo_id=odoo_id, sent_at=timezone.now(), failed_at=None, retired_title=""):
        return True
    return CatalogEntry.objects.filter(pk=entry.pk, revision=entry.revision, sent_at__isnull=False).exists()


def flush_catalog(entry_id=None, limit=100):
    pending = CatalogEntry.objects.filter(sent_at=None)
    if entry_id is not None:
        pending = pending.filter(pk=entry_id)
    sent = 0
    for entry in pending.order_by(F("failed_at").asc(nulls_first=True), "pk")[:limit]:
        try:
            sent += _deliver(entry)
        except (OdooError, ValidationError):
            continue
    return {"sent": sent, "pending": pending.count()}


@shared_task
def send_catalog(entry_id=None):
    if plugin_settings.CARE_ODOO_CATALOG_SYNC:
        return flush_catalog(entry_id)


@current_app.on_after_finalize.connect
def schedule_catalog_sync(sender, **kwargs):
    if plugin_settings.CARE_ODOO_CATALOG_SYNC:
        sender.add_periodic_task(60, send_catalog.s(), name="care_odoo_community_send_catalog")


class CatalogImport:
    """Explicit CLI backfills share the revision history and delivery checks used by workers."""

    def sync(self, record):
        entry = CatalogEntry.objects.get(pk=_queue(record))
        if not _deliver(entry):
            raise OdooError("The CARE catalog changed during import. Retry the current version.")
