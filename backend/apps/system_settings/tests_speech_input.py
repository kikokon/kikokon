"""TW-109: Mikrofoneingabe ist abschaltbar und standardmäßig aus."""
import json

from django.test import TestCase
from config.test_client import ApiReader


class SpeechInputSettingsTests(TestCase):
    def _put(self, body):
        return self.client.put("/api/v1/settings/", headers={"X-KIKokon-Role": "ADMIN"}, data=json.dumps(body), content_type="application/json")

    def test_speech_input_is_off_by_default_and_can_be_switched_on_with_a_language(self):
        current = ApiReader().get("/api/v1/settings/", role="ADMIN").json()
        self.assertEqual((current["speech_input_enabled"], current["speech_input_language"]), (False, "de-DE"))
        res = self._put({"speech_input_enabled": True, "speech_input_language": "de-AT"})
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual((res.json()["speech_input_enabled"], res.json()["speech_input_language"]), (True, "de-AT"))

    def test_language_must_be_a_language_tag(self):
        for bad in ("deutsch", "de", "de-at", "de-DE; rm", ""):
            self.assertEqual(self._put({"speech_input_language": bad}).status_code, 422, bad)
