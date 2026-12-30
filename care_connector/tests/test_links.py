from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestCareLinks(TransactionCase):
    def test_bases_are_per_company_and_links_change_without_reimport(self):
        company = self.env.company.sudo()
        company.care_base_url = "https://care.example.org/site-a/"
        other = self.env["res.company"].sudo().create({"name": "Separate company"})
        self.assertFalse(other._care_url("facility", "1"))
        self.assertEqual(
            company._care_url("facility", "a b"), "https://care.example.org/site-a/facility/a%20b"
        )
        company.care_base_url = "http://localhost:4000"
        url = company._care_url("billing", query={"ref": "a b"})
        self.assertEqual(
            company._care_open(url),
            {
                "type": "ir.actions.act_url",
                "url": "http://localhost:4000/billing?ref=a+b",
                "target": "new",
            },
        )
        with self.assertRaises(ValidationError):
            company._care_open("https://other.example.org/billing")
        for value in (None, "", "a/b", "..", "%2e", "?foo", "#tab", "a\\b"):
            self.assertFalse(company._care_url("facility", value))

    def test_invalid_base_is_rejected(self):
        for value in (
            "care.example.org",
            "//example.org",
            "javascript:alert(1)",
            "http://care.example.org",
            "https://user:pass@care.example.org",
            "https://care.example.org?q=1",
            "https://care.example.org/#fragment",
            "https://care.example.org/../",
            "https://care.example.org:70000",
            "https://care.example.org\\other",
        ):
            with self.subTest(value=value), self.assertRaises(ValidationError), self.env.cr.savepoint():
                self.env.company.sudo().care_base_url = value
