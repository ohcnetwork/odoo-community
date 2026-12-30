from uuid import uuid5

from django.db import models


class OdooStock(models.Model):
    """The inventory row is also the lock shared by CARE dispensing and Odoo snapshots."""

    item = models.OneToOneField("emr.InventoryItem", primary_key=True, on_delete=models.PROTECT)
    synced_at = models.DateTimeField(null=True)
    # Odoo can withdraw a lot from use before the manufacturer’s printed expiry.
    removal_date = models.DateTimeField(null=True)
    revision = models.PositiveBigIntegerField(default=0)


class StockMove(models.Model):
    """Durable stock outbox and return allocations. Retain acknowledged rows for reversals."""

    class Action(models.TextChoices):
        DISPENSE = "dispense"
        HOLD_DISPENSE = "hold_dispense"
        RELEASE_DISPENSE = "release_dispense"
        CANCEL = "cancel"
        RETURN = "return"
        CANCEL_RETURN = "cancel_return"
        RESERVE = "reserve"
        RELEASE = "release"
        TRANSFER = "transfer"
        CANCEL_TRANSFER = "cancel_transfer"

    stock = models.ForeignKey(OdooStock, on_delete=models.PROTECT)
    destination = models.ForeignKey(OdooStock, null=True, on_delete=models.PROTECT, related_name="incoming_moves")
    order_id = models.UUIDField(null=True)
    # One native Odoo move for the full lifecycle, including an abandoned dispatch.
    reserved_move_id = models.PositiveBigIntegerField(null=True, unique=True)
    source_id = models.UUIDField()
    dispense_id = models.UUIDField(null=True)
    action = models.CharField(max_length=16, choices=Action)
    quantity = models.DecimalField(max_digits=20, decimal_places=6)
    created_at = models.DateTimeField(auto_now_add=True)
    sent_at = models.DateTimeField(null=True)
    failed_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["source_id", "dispense_id", "action"], name="care_odoo_unique_move"),
            models.CheckConstraint(condition=models.Q(quantity__gt=0), name="care_odoo_positive_move"),
            models.UniqueConstraint(
                fields=["source_id", "action"],
                condition=models.Q(destination__isnull=False),
                name="care_odoo_unique_transfer",
            ),
            models.UniqueConstraint(
                fields=["source_id"],
                condition=models.Q(action__in=["reserve", "transfer", "release"]),
                name="care_odoo_transfer_lifecycle",
            ),
            models.UniqueConstraint(
                fields=["source_id"],
                condition=models.Q(action__in=["hold_dispense", "dispense", "release_dispense"]),
                name="care_odoo_dispense_lifecycle",
            ),
            models.CheckConstraint(
                condition=(
                    ~models.Q(action__in=["reserve", "release", "hold_dispense", "release_dispense"])
                    | (
                        models.Q(reserved_move_id__isnull=False)
                        & (~models.Q(action__in=["reserve", "hold_dispense"]) | models.Q(sent_at__isnull=False))
                    )
                ),
                name="care_odoo_confirmed_reservation",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        action__in=["reserve", "release", "transfer", "cancel_transfer"],
                        destination__isnull=False,
                        order_id__isnull=False,
                        dispense_id__isnull=True,
                    )
                    & ~models.Q(stock=models.F("destination"))
                )
                | models.Q(
                    action__in=["dispense", "hold_dispense", "release_dispense", "cancel", "return", "cancel_return"],
                    destination__isnull=True,
                    order_id__isnull=True,
                    dispense_id__isnull=False,
                ),
                name="care_odoo_stock_route",
            ),
        ]
        indexes = [
            models.Index(fields=["stock", "id"], condition=models.Q(sent_at=None), name="care_odoo_pending"),
        ]

    @property
    def event_id(self):
        # A single patient return can cover multiple dispenses of the same batch.
        token = self.source_id
        if self.action in (self.Action.RETURN, self.Action.CANCEL_RETURN):
            token = uuid5(self.source_id, str(self.dispense_id))
        if self.action in (self.Action.RESERVE, self.Action.RELEASE):
            return f"{token}:transfer"
        if self.action in (self.Action.HOLD_DISPENSE, self.Action.RELEASE_DISPENSE):
            return f"{token}:dispense"
        return f"{token}:{self.action}"


class BillingEvent(models.Model):
    """Freeze document contents at issue. Erase the queued payload on acknowledgement."""

    class Operation(models.TextChoices):
        INVOICE = "invoice"
        PAYMENT = "payment"
        CANCEL_INVOICE = "cancel_invoice"
        CANCEL_PAYMENT = "cancel_payment"

    operation = models.CharField(max_length=16, choices=Operation)
    document_id = models.UUIDField()
    account_id = models.UUIDField()
    payload = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)
    sent_at = models.DateTimeField(null=True)
    failed_at = models.DateTimeField(null=True)
    odoo_id = models.PositiveBigIntegerField(null=True)
    odoo_number = models.CharField(max_length=1024, default="")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["operation", "document_id"], name="care_odoo_unique_document"),
        ]
        indexes = [
            models.Index(fields=["account_id", "id"], condition=models.Q(sent_at=None), name="care_odoo_billing")
        ]


class CatalogEntry(models.Model):
    """One durable delivery request per CARE service or category, retaining its last Odoo acknowledgement."""

    class Kind(models.TextChoices):
        SERVICE = "service"
        CATEGORY = "category"

    kind = models.CharField(max_length=8, choices=Kind)
    source_id = models.UUIDField()
    revision = models.PositiveIntegerField(default=1)
    sent_at = models.DateTimeField(null=True)
    failed_at = models.DateTimeField(null=True)
    odoo_id = models.PositiveBigIntegerField(null=True)
    # A hard delete can outlive the source. Keep the label only until Odoo acknowledges retirement.
    retired_title = models.CharField(max_length=255, default="")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["kind", "source_id"], name="care_odoo_catalog_source"),
        ]
        indexes = [
            models.Index(fields=["failed_at", "id"], condition=models.Q(sent_at=None), name="care_odoo_catalog_pending")
        ]


class OdooStore(models.Model):
    """Bind a CARE dispensing store before the first stock receipt arrives."""

    location = models.OneToOneField("emr.FacilityLocation", primary_key=True, on_delete=models.PROTECT)
    odoo_location_id = models.PositiveBigIntegerField(unique=True)


class KnowledgeEntry(models.Model):
    """Last queued clinical definition and the corresponding Odoo variant."""

    source_id = models.UUIDField(unique=True)
    revision = models.PositiveBigIntegerField(default=1)
    sent_at = models.DateTimeField(null=True)
    failed_at = models.DateTimeField(null=True)
    odoo_id = models.PositiveBigIntegerField(null=True)
    payload = models.JSONField(default=dict)
