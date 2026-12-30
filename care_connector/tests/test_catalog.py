from uuid import uuid4

from odoo.tests import TransactionCase, tagged
from pydantic import ValidationError

from ..authentication.authenticate_user import CareError
from ..pydantic_models.product_category import CategoryData
from ..pydantic_models.product_product import ProductData
from ..resources.product_category import CategoryUtility
from ..resources.product_product import ProductUtility


@tagged("post_install", "-at_install")
class TestCareCatalog(TransactionCase):
    def setUp(self):
        super().setUp()
        self.env.company.sudo().care_base_url = "https://care.example.test"
        self.facility = str(uuid4())
        self.category = CategoryData(
            x_care_id=str(uuid4()),
            category_name="Consultations",
            facility_external_id=self.facility,
            slug=f"f-{self.facility}-consultations",
            source_revision=1,
        )
        self.product = ProductData(
            x_care_id=str(uuid4()),
            product_name="Initial visit",
            mrp=125,
            category=self.category,
            facility_external_id=self.facility,
            slug=f"f-{self.facility}-initial-visit",
            source_revision=1,
            status="active",
        )

    def _sync(self, **updates):
        return ProductUtility.get_or_create_product(self.env, self.product.model_copy(update=updates))

    def test_links_and_parentage(self):
        root = CategoryUtility.get_or_create_category(self.env, self.category)
        child = self.category.model_copy(
            update={
                "x_care_id": str(uuid4()),
                "category_name": "Visits",
                "slug": f"f-{self.facility}-visits",
                "parent_x_care_id": self.category.x_care_id,
            }
        )
        service = self._sync(category=child)
        base = f"https://care.example.test/facility/{self.facility}/settings/charge_item_definitions"
        self.assertEqual(service.product_tmpl_id.care_url, f"{base}/{self.product.slug}")
        self.assertEqual(service.categ_id.care_url, f"{base}/categories/{child.slug}")
        self.assertEqual(service.categ_id.parent_id, root)
        self.assertEqual(service.type, "service")
        self.assertFalse(service.purchase_ok)
        self.env.company.sudo().care_base_url = False
        self.assertFalse(service.product_tmpl_id.care_url)
        self.assertFalse(service.categ_id.care_url)

    def test_archive_and_reactivate_same_service(self):
        service = self._sync()
        self.assertEqual(self._sync(source_revision=3, status="retired", mrp=0), service)
        self._sync(source_revision=2, product_name="Late", mrp=13)
        self.assertFalse(service.active)
        self.assertEqual(service.list_price, 125)
        self.assertEqual(self._sync(source_revision=4, status="draft"), service)
        self.assertFalse(service.active)
        self.assertEqual(self._sync(source_revision=5, mrp=250), service)
        self.assertTrue(service.active)
        self.assertEqual(service.list_price, 250)
        self.assertEqual(
            ProductUtility.get_or_create_product(self.env, self.product, for_invoice=True), service
        )
        self.assertEqual(service.list_price, 250)

    def test_category_retirement_preserves_service_links(self):
        category = CategoryUtility.get_or_create_category(self.env, self.category)
        newer = self.category.model_copy(update={"category_name": "Renamed", "source_revision": 2})
        CategoryUtility.get_or_create_category(self.env, newer)
        service = self._sync()
        self.assertEqual(category.name, "Renamed")
        CategoryUtility.get_or_create_category(
            self.env, newer.model_copy(update={"retired": True, "source_revision": 3})
        )
        CategoryUtility.get_or_create_category(self.env, self.category)
        self.assertTrue(category.care_retired)
        self.assertFalse(category.care_url)
        self.assertEqual(service.categ_id, category)

    def test_invalid_scope_and_missing_parent_fail(self):
        with self.assertRaises(ValidationError):
            ProductData.model_validate({**self.product.model_dump(), "slug": "f-invalid/../item"})
        with self.assertRaises(ValidationError):
            ProductData.model_validate({**self.product.model_dump(), "facility_external_id": uuid4()})
        with self.assertRaises(CareError):
            CategoryUtility.get_or_create_category(
                self.env, self.category.model_copy(update={"parent_x_care_id": "missing"})
            )
        self._sync()
        with self.assertRaises(CareError):
            self._sync(facility_external_id=uuid4())
