from django.apps import apps
from django.test import SimpleTestCase


class DoctorAppTests(SimpleTestCase):
    def test_registered_app_keeps_health_available(self):
        self.assertTrue(apps.is_installed("apps.doctor"))
        self.assertEqual(self.client.get("/api/v1/health").status_code, 200)
