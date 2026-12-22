from types import SimpleNamespace

from django.test import SimpleTestCase
from rest_framework.exceptions import ValidationError

from care_odoo_community.resources.account_move_payment.payment import counter_for, journal_type_for
from care_odoo_community.resources.product_category.spec import CategoryData
from care_odoo_community.resources.utils import get_all_discounts


class DiscountTests(SimpleTestCase):
    def discounts(self, *components):
        item = SimpleNamespace(unit_price_components=list(components), total_price_components=list(components))
        return get_all_discounts(item)

    def test_a_discount_without_a_code_gets_its_own_group(self):
        coded = {"monetary_component_type": "discount", "factor": 10, "amount": 5, "code": {"code": "staff"}}
        plain = {"monetary_component_type": "discount", "amount": 15.55}
        first, second = self.discounts(coded, plain)
        self.assertEqual((first.discount_group.x_care_id, first.discount_group.name), ("staff", "staff"))
        self.assertEqual((second.discount_group.x_care_id, second.name), ("other", "Other discount"))
        self.assertEqual(float(second.rate), 15.55)


class CategoryTests(SimpleTestCase):
    def test_no_category(self):
        self.assertEqual(CategoryData.of(None).x_care_id, "uncategorized")
        parent = SimpleNamespace(title="Drugs", external_id=1, parent=None)
        data = CategoryData.of(SimpleNamespace(title="Tablets", external_id=2, parent=parent))
        self.assertEqual((data.category_name, data.x_care_id, data.parent_x_care_id), ("Tablets", "2", "1"))


class PaymentMethodTests(SimpleTestCase):
    def test_upi(self):
        def journal(method, is_credit_note=False):
            return journal_type_for(SimpleNamespace(method=method, is_credit_note=is_credit_note)).value

        self.assertEqual((journal("upi"), journal("upi", is_credit_note=True)), ("upi", "bank"))
        self.assertEqual((journal("ddpo"), journal("something new")), ("bank", "bank"))

    def test_an_online_payment_has_no_counter_or_cashier(self):
        def counter(location, created_by):
            facility = SimpleNamespace(external_id="f1")
            data = counter_for(SimpleNamespace(location=location, created_by=created_by, facility=facility))
            return (data.x_care_id, data.cashier_id, data.counter_name)

        user = SimpleNamespace(external_id="u1")
        self.assertEqual(counter(SimpleNamespace(external_id="l1", name="Desk"), user), ("l1", "u1", "Desk"))
        self.assertEqual(counter(None, None), ("online-f1", "online", "Online payments"))
        with self.assertRaisesMessage(ValidationError, "Choose the billing counter"):
            counter(None, user)
