"""Send CARE Product Knowledge to Odoo independently of batches and dispensing stock."""

import logging
from itertools import batched

from care.emr.models.product_knowledge import ProductKnowledge
from django.db import transaction
from django.db.models import OuterRef, Subquery
from django.db.models.signals import post_delete, post_save, pre_save
from django.dispatch import receiver
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from care_odoo_community.connector.connector import OdooConnectionError, OdooConnector, OdooError
from care_odoo_community.models import KnowledgeEntry, OdooStock
from care_odoo_community.settings import plugin_settings

logger = logging.getLogger(__name__)
IDENTITY = {"external_id", "facility", "facility_id", "base_unit", "product_type"}
TRACKED = IDENTITY | {"status", "deleted", "name", "slug", "alternate_identifier", "code"}
LIMITS = {"name": 512, "product_type": 128, "unit_system": 512, "unit_code": 128, "unit_display": 256}


def _sources():
    # CARE's default manager hides soft deletes. Load just the fields used in the export.
    return ProductKnowledge._base_manager.select_related("facility").only(
        "pk",
        "external_id",
        "facility__external_id",
        "facility__deleted",
        "name",
        "slug",
        "alternate_identifier",
        "code",
        "status",
        "deleted",
        "product_type",
        "base_unit",
    )


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _payload(source):
    unit = source.base_unit if isinstance(source.base_unit, dict) else {}
    coding = source.code if isinstance(source.code, dict) else {}
    return {
        "knowledge_id": str(source.external_id),
        "facility_id": str(source.facility.external_id) if source.facility_id else None,
        "name": _text(source.name),
        "slug": _text(source.slug),
        "alternate_identifier": _text(source.alternate_identifier),
        "code": _text(coding.get("code")),
        "code_system": _text(coding.get("system")),
        "product_type": _text(source.product_type),
        "unit_system": _text(unit.get("system")),
        "unit_code": _text(unit.get("code")),
        "unit_display": _text(unit.get("display")) or _text(unit.get("code")),
        "active": source.status == "active"
        and not source.deleted
        and not (source.facility_id and source.facility.deleted),
    }


def _valid(payload):
    return not payload.get("_conflict") and all(0 < len(payload.get(key, "")) <= limit for key, limit in LIMITS.items())


def _remapped(previous, current):
    # Records with incomplete data may be corrected before their first export.
    identity = ["knowledge_id", "facility_id"]
    if 0 < len(previous["product_type"]) <= LIMITS["product_type"]:
        identity.append("product_type")
    if all(0 < len(previous[key]) <= LIMITS[key] for key in ("unit_system", "unit_code")):
        identity.extend(("unit_system", "unit_code"))
    return any(previous[key] != current[key] for key in identity)


@receiver(pre_save, sender=ProductKnowledge)
def preserve_knowledge_identity(sender, instance, raw=False, update_fields=None, **kwargs):
    if raw or not instance.pk or not plugin_settings.CARE_ODOO_INVENTORY_SYNC:
        return
    if update_fields and update_fields.isdisjoint(IDENTITY | {"deleted"}):
        return
    old = _sources().filter(pk=instance.pk).first()
    if not old:
        return
    managed = OdooStock.objects.filter(item__product__product_knowledge_id=old.pk).exists()
    if managed and instance.deleted and not old.deleted:
        raise ValidationError("Stock uses this Product Knowledge record. Retire it instead of deleting it")
    previous = KnowledgeEntry.objects.filter(source_id=old.external_id).values_list("payload", flat=True).first()
    if not previous and managed:
        previous = _payload(old)
    if previous and _remapped(previous, _payload(instance)):
        raise ValidationError(
            "Create a new Product Knowledge record to change its identity, facility, product type or base unit"
        )


def _desired(source, previous):
    if source is None:
        # A hard deletion can happen even while the plugin is disabled.
        if not previous:
            return None
        archived = dict(previous, active=False)
        archived.pop("_conflict", None)
        return archived
    current = _payload(source)
    if not current["active"] and not previous:
        return None  # Never publish an unseen draft or retired item.
    if previous and _remapped(previous, current):
        # Bulk edits bypass signals. Preserve the original identity for repair and block delivery.
        return dict(previous, _conflict=True)
    return current


@transaction.atomic
def _queue(source_ids):
    # Serialize writers in source -> outbox order. Re-read under lock so an old scan or partial
    # save cannot overwrite a newer edit. No network requests are made under these locks.
    sources = {
        obj.external_id: obj
        for obj in _sources().filter(external_id__in=source_ids).select_for_update(of=("self",)).order_by("pk")
    }
    entries = {
        entry.source_id: entry
        for entry in KnowledgeEntry.objects.select_for_update().filter(source_id__in=source_ids).order_by("pk")
    }
    new, changed = [], []
    for source_id in source_ids:
        entry = entries.get(source_id)
        previous = entry.payload if entry else None
        payload = _desired(sources.get(source_id), previous)
        if not payload or payload == previous:
            continue
        if not entry:
            entry = KnowledgeEntry(source_id=source_id)
            new.append(entry)
        else:
            entry.revision += 1
            entry.sent_at = None
            changed.append(entry)
        entry.payload = payload
        entry.failed_at = None if _valid(payload) else timezone.now()
        if entry.failed_at:
            logger.warning("Check CARE Product Knowledge identity and base unit for %s", source_id)

    KnowledgeEntry.objects.bulk_create(new)
    KnowledgeEntry.objects.bulk_update(changed, ["payload", "revision", "sent_at", "failed_at"])


@receiver([post_save, post_delete], sender=ProductKnowledge)
def queue_knowledge(sender, instance, raw=False, update_fields=None, **kwargs):
    if raw or not plugin_settings.CARE_ODOO_INVENTORY_SYNC:
        return
    if not update_fields or TRACKED.intersection(update_fields):
        _queue([sender._meta.get_field("external_id").to_python(instance.external_id)])


def _changes():
    # Only changed rows need a lock, even on a full reconciliation. The subquery uses the unique source ID.
    previous = KnowledgeEntry.objects.filter(source_id=OuterRef("external_id")).values("payload")
    for source in _sources().annotate(previous=Subquery(previous)).order_by("pk").iterator(chunk_size=500):
        if _desired(source, source.previous) != source.previous:
            yield source.external_id
    missing = KnowledgeEntry.objects.filter(payload__active=True).exclude(
        source_id__in=ProductKnowledge._base_manager.values("external_id")
    )
    yield from missing.values_list("source_id", flat=True).iterator(chunk_size=500)


@transaction.atomic
def _finish(batch, product_ids=None):
    """A retry, stale response or concurrent edit must not acknowledge a different revision."""
    expected = {entry.pk: entry.revision for entry in batch}
    pending = KnowledgeEntry.objects.select_for_update().filter(pk__in=expected, sent_at=None).order_by("pk")
    now = timezone.now()
    changed = []
    for entry in pending:
        if entry.revision != expected[entry.pk]:
            continue
        if product_ids is None:
            entry.failed_at = now
        else:
            entry.odoo_id = product_ids[entry.pk]
            entry.sent_at = now
            entry.failed_at = None
        changed.append(entry)
    KnowledgeEntry.objects.bulk_update(changed, ["odoo_id", "sent_at", "failed_at"])
    return len(changed) if product_ids is not None else 0


def _acknowledgements(batch, response):
    items = response.get("items") if isinstance(response, dict) else None
    if not isinstance(items, list) or len(items) != len(batch):
        return None
    ids = {}
    for entry, item in zip(batch, items, strict=True):
        product_id = item.get("product_id") if isinstance(item, dict) else None
        if (
            type(product_id) is not int
            or not 0 < product_id <= 2**31 - 1
            or item.get("knowledge_id") != str(entry.source_id)
            or type(item.get("revision")) is not int
            or item["revision"] != entry.revision
            or entry.odoo_id not in (None, product_id)
            or product_id in ids.values()
        ):
            return None
        ids[entry.pk] = product_id
    return ids


def _send(batch):
    items = [dict(entry.payload, revision=entry.revision) for entry in batch]
    try:
        response = OdooConnector.call_api("api/care/inventory/knowledge", {"items": items})
    except OdooConnectionError:
        _finish(batch)
        raise
    except OdooError as exc:
        # Denied access, a missing endpoint or an invalid response affects all products.
        if exc.http_status not in (None, 400, 409):
            _finish(batch)
            raise
        # Odoo rejects the entire transaction on a single invalid item. Isolate that item.
        if len(batch) > 1:
            mid = len(batch) // 2
            return _send(batch[:mid]) + _send(batch[mid:])
        logger.error("Odoo rejected CARE Product Knowledge %s", batch[0].source_id)
        return _finish(batch)
    product_ids = _acknowledgements(batch, response)
    if not product_ids:
        logger.error("Invalid Odoo Product Knowledge acknowledgement")
    return _finish(batch, product_ids)


def sync_knowledge():
    """Backfill, reconcile missed writes, and deliver each pending revision at most once per pass."""
    if not plugin_settings.CARE_ODOO_INVENTORY_SYNC:
        return None
    for source_ids in batched(_changes(), 500, strict=False):
        _queue(source_ids)
    pending = KnowledgeEntry.objects.filter(sent_at=None)
    ready = (e for e in pending.order_by("pk").iterator(chunk_size=500) if _valid(e.payload))
    sent = sum(_send(batch) for batch in batched(ready, 100, strict=False))
    return {"sent": sent, "pending": pending.count()}
