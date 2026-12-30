from datetime import timedelta
from uuid import uuid4

from pydantic import ValidationError as RequestError

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, tagged

from odoo.addons.care_connector.authentication.authenticate_user import CareError

from ..knowledge import KnowledgeRequest


@tagged("post_install", "-at_install")
class TestKnowledge(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.user = (
            cls.env["res.users"]
            .with_context(no_reset_password=True)
            .create(
                {
                    "login": "care-knowledge-test",
                    "name": "CARE inventory",
                    "group_ids": [
                        Command.set(
                            [
                                cls.env.ref(group).id
                                for group in (
                                    "base.group_user",
                                    "stock.group_stock_user",
                                    "care_connector.group_care_integration",
                                )
                            ]
                        )
                    ],
                }
            )
        )
        cls.products = cls.env["product.template"]
        cls.service = cls.products.with_user(cls.user)
        cls.item = {
            "knowledge_id": str(uuid4()),
            "facility_id": str(uuid4()),
            "name": "Tablet",
            "product_type": "medication",
            "unit_system": "http://unitsofmeasure.org",
            "unit_code": "{tbl}",
            "unit_display": "tablet",
            "active": True,
            "revision": 1,
        }

    def sync(self, *items):
        return self.service._care_sync_knowledge(
            KnowledgeRequest.model_validate({"items": list(items)}).items
        )

    def variant(self, **changes):
        (result,) = self.sync({**self.item, **changes})
        return self.env["product.product"].browse(result["product_id"])

    def test_exact_identity_and_replay(self):
        other = self.products.create({"name": self.item["name"]})
        global_item = {**self.item, "knowledge_id": str(uuid4()), "facility_id": None}
        first, second = self.sync(self.item, global_item)
        self.assertEqual(self.sync(global_item, self.item), [second, first])
        self.assertNotEqual(first["product_id"], second["product_id"])
        product = self.variant()
        self.assertEqual(
            first, {"product_id": product.id, "knowledge_id": self.item["knowledge_id"], "revision": 1}
        )
        self.assertNotEqual(product.product_tmpl_id, other)
        self.assertEqual(product.company_id, self.env.company)
        self.assertEqual(product.care_facility_uuid, self.item["facility_id"])
        self.assertFalse(self.variant(**global_item).care_facility_uuid)
        self.assertEqual(product.uom_id, self.env.ref("uom.product_uom_unit"))
        self.assertTrue(product.is_storable)
        self.assertEqual(product.tracking, "lot")
        self.assertTrue(product.use_expiration_date)
        self.assertTrue(product.purchase_ok)
        self.assertFalse(product.x_care_id)

    def test_revisions_and_identity(self):
        product = self.variant(active=False, revision=2)
        self.assertFalse(product.care_knowledge_active)
        self.assertTrue(product.active)
        self.assertTrue(product.product_tmpl_id.active)
        with self.assertRaises(CareError):
            self.variant()
        with self.assertRaises(CareError):
            self.variant(revision=2)
        for field in ("facility_id", "product_type", "unit_system", "unit_code"):
            with self.subTest(field=field), self.assertRaises(CareError):
                self.variant(revision=3, **{field: str(uuid4())})
        self.assertEqual(self.variant(name="New name", revision=3, unit_display="Tablet"), product)
        self.assertEqual(product.name, "New name")
        self.assertEqual(product.care_unit_display, "Tablet")
        self.assertTrue(product.care_knowledge_active)
        self.assertEqual(self.variant(revision=4, active=False), product)
        self.assertFalse(product.care_knowledge_active)
        self.assertTrue(product.active)

    def test_request_limits(self):
        for items in (
            [],
            [self.item, self.item],
            [{**self.item, "name": " "}],
            [{**self.item, "revision": 0}],
            [{**self.item, "active": "false"}],
            [{**self.item, "company_id": 1}],
            [{**self.item, "knowledge_id": str(uuid4())} for _ in range(101)],
        ):
            with self.assertRaises(RequestError):
                KnowledgeRequest.model_validate({"items": items})

    def test_groups_and_company(self):
        for group in ("stock.group_stock_user", "care_connector.group_care_integration"):
            with self.subTest(group=group):
                group_id = self.env.ref(group).id
                self.user.write({"group_ids": [Command.unlink(group_id)]})
                with self.assertRaises(AccessError):
                    self.variant()
                self.user.write({"group_ids": [Command.link(group_id)]})
        original = self.variant()
        other = self.env["res.company"].create({"name": "Other stock company"})
        self.user.write({"company_ids": [Command.link(other.id)]})
        self.service = self.service.with_company(other)
        product = self.variant()
        self.assertNotEqual(original, product)
        self.assertEqual(original.company_id, self.env.company)
        self.assertEqual(product.company_id, other)

    def test_protected_mapping_and_pack_configuration(self):
        with self.assertRaises(ValidationError):
            self.products.with_context(_care_knowledge_sync=True).create(
                {
                    "name": "Forged",
                    "care_knowledge_uuid": self.item["knowledge_id"],
                }
            )
        with self.assertRaises(ValidationError):
            self.products.with_context(default_care_knowledge_uuid=self.item["knowledge_id"]).create(
                {"name": "Forged"}
            )
        product = self.variant()
        template = product.product_tmpl_id
        pack = self.env.ref("uom.product_uom_pack_6")
        for values in (
            {"name": "Edited"},
            {"care_knowledge_uuid": False},
            {"uom_id": pack.id},
            {"tracking": "serial"},
            {"use_expiration_date": False},
            {"is_storable": False},
            {"store_by": "quantity"},
            {"company_id": False},
            {"active": False},
            {"care_knowledge_active": False},
            {"x_care_id": str(uuid4())},
        ):
            with self.subTest(values=values), self.assertRaises(ValidationError):
                template.write(values)
        with self.assertRaises(ValidationError):
            product.write({"active": False})
        with self.assertRaises(ValidationError):
            product.write({"care_unit_code": "box"})
        with self.assertRaises(ValidationError):
            product.update_field_translations("name", {"en_US": "Edited"})
        with self.assertRaises(ValidationError):
            product.unlink()
        with self.assertRaises(ValidationError):
            template.unlink()
        with self.assertRaises(ValidationError):
            self.env["product.product"].create({"product_tmpl_id": template.id})
        template.write({"uom_ids": [Command.link(pack.id)]})
        self.assertIn(pack, product.uom_ids)
        vendor = self.env["res.partner"].create({"name": "Vendor"})
        template.write({"seller_ids": [Command.create({"partner_id": vendor.id, "uom_id": pack.id})]})
        self.assertEqual(product.seller_ids.uom_id, pack)
        self.assertEqual(product.uom_id, self.env.ref("uom.product_uom_unit"))
        duplicate = template.copy()
        self.assertFalse(duplicate.care_knowledge_uuid)
        duplicate.product_variant_id.update_field_translations("name", {"en_US": "Independent product"})
        self.assertEqual(duplicate.name, "Independent product")

    def test_batch_expiry_is_explicit(self):
        product = self.variant()
        values = {"name": "Batch-1", "product_id": product.id, "company_id": product.company_id.id}
        lot = self.env["stock.lot"].create(values)
        self.assertFalse(lot.expiration_date)
        expiry = fields.Datetime.now() + timedelta(days=100)
        dated = self.env["stock.lot"].create({**values, "name": "Batch-2", "expiration_date": expiry})
        self.assertEqual(dated.expiration_date, expiry)
        location = (
            self.env["stock.warehouse"]
            .search([("company_id", "=", self.env.company.id)], limit=1)
            .lot_stock_id
        )
        lines = self.env["stock.move"].action_generate_lot_line_vals(
            {
                "default_product_id": product.id,
                "default_quantity": 1,
                "default_tracking": "lot",
                "default_location_dest_id": location.id,
            },
            "generate",
            "Batch-3",
            1,
            "",
        )
        self.assertFalse(lines[0]["expiration_date"])

    def test_facility_link_and_clinical_identifiers(self):
        self.env.company.care_base_url = "https://care.example.org"
        product = self.variant(
            slug="f-example", code="R-12", code_system="https://example.org", alternate_identifier="A"
        )
        self.assertEqual(product.care_clinical_code, "R-12")
        self.assertEqual(product.care_alternate_identifier, "A")
        self.assertEqual(
            product.care_knowledge_url,
            f"https://care.example.org/facility/{self.item['facility_id']}/settings/product_knowledge/f-example",
        )
        self.variant(revision=2, slug="../settings")
        self.assertFalse(product.care_knowledge_url)
