from django.test import TestCase, override_settings

from apps.git_server.config import GITHUB_LIMITED

SECRET = "geheimer-pruefwert"
EMPTY = {name: "" for name in (
    "GIT_SERVER", "FORGEJO_BASE_URL", "FORGEJO_API_TOKEN", "GITHUB_API_BASE_URL", "GITHUB_API_TOKEN", "WEBHOOK_SECRET",
)}


class GitServerStatusTests(TestCase):
    def status(self, role="ADMIN", expected=200, **values):
        auth = {"KIKOKON_API_TOKEN": "pruef-token", "KIKOKON_API_TOKEN_ROLE": role}
        with override_settings(**{**EMPTY, **auth, **values}):
            response = self.client.get("/api/v1/settings/git-server", HTTP_AUTHORIZATION="Bearer pruef-token")
        self.assertEqual(response.status_code, expected)
        self.assertNotIn(SECRET, response.content.decode())
        return response.json()

    def test_forgejo_without_error(self):
        data = self.status(FORGEJO_BASE_URL="https://git.example.org", FORGEJO_API_TOKEN=SECRET)
        self.assertEqual(data, {"server": "forgejo", "error": "", "values": [
            {"name": "FORGEJO_BASE_URL", "is_set": True},
            {"name": "FORGEJO_API_TOKEN", "is_set": True},
            {"name": "WEBHOOK_SECRET", "is_set": False},
        ]})

    def test_missing_value_is_named(self):
        data = self.status(GIT_SERVER="github", GITHUB_API_BASE_URL="https://api.example.org", WEBHOOK_SECRET=SECRET)
        self.assertEqual((data["server"], data["error"]), ("github", "GIT_SERVER ist github, aber GITHUB_API_TOKEN ist nicht konfiguriert."))
        self.assertEqual({v["name"]: v["is_set"] for v in data["values"]},
                         {"GITHUB_API_BASE_URL": True, "GITHUB_API_TOKEN": False, "WEBHOOK_SECRET": True})

    def test_complete_github_still_names_the_limit(self):
        data = self.status(GIT_SERVER="github", GITHUB_API_BASE_URL="https://api.example.org", GITHUB_API_TOKEN=SECRET, WEBHOOK_SECRET=SECRET)
        self.assertEqual(data["error"], GITHUB_LIMITED)

    def test_unknown_server_does_not_repeat_the_value(self):
        data = self.status(GIT_SERVER=SECRET, GITHUB_API_TOKEN=SECRET, FORGEJO_API_TOKEN=SECRET)
        self.assertEqual(data["server"], "")
        self.assertIn("unbekannten Wert", data["error"])
        self.assertEqual(data["values"], [])

    def test_only_admins_see_the_configuration(self):
        for role in ("DEVELOPER", "PRODUCT_OWNER"):
            with self.subTest(role=role):
                self.status(role=role, expected=403)
