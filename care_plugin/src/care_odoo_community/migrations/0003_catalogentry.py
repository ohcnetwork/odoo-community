from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("care_odoo_community", "0002_billingevent")]

    operations = [
        migrations.CreateModel(
            name="CatalogEntry",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("kind", models.CharField(choices=[("service", "Service"), ("category", "Category")], max_length=8)),
                ("source_id", models.UUIDField()),
                ("revision", models.PositiveIntegerField(default=1)),
                ("sent_at", models.DateTimeField(null=True)),
                ("failed_at", models.DateTimeField(null=True)),
                ("odoo_id", models.PositiveBigIntegerField(null=True)),
                ("retired_title", models.CharField(default="", max_length=255)),
            ],
            options={
                "indexes": [
                    models.Index(
                        condition=models.Q(sent_at=None), fields=["failed_at", "id"], name="care_odoo_catalog_pending"
                    )
                ],
                "constraints": [models.UniqueConstraint(fields=("kind", "source_id"), name="care_odoo_catalog_source")],
            },
        ),
    ]
