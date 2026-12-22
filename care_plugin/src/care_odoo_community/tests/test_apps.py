from unittest import mock

from django.apps import apps
from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase


class AppConfigTests(SimpleTestCase):
    def test_refuses_to_run_beside_the_enterprise_plugin(self):
        with mock.patch.object(apps, "is_installed", return_value=True):
            with self.assertRaisesMessage(ImproperlyConfigured, "not both"):
                apps.get_app_config("care_odoo_community").ready()
