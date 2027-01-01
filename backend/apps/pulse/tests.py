from django.test import Client, TestCase
from config.test_client import ApiReader

from apps.pulse.models import TeamPulseFeedback


class PulseApiTests(TestCase):
    def setUp(self):
        self.client = ApiReader()

    def test_submit_and_get_pulse_summary(self):
        res = self.client.post(
            "/api/v1/pulse",
            data={
                "submitter_role": "DEVELOPER",
                "friction_score": 2,
                "category": "Tooling",
                "feedback_notes": "Worktree-Isolation läuft stabil.",
            },
            content_type="application/json",
        )
        self.assertIn(res.status_code, (200, 201))
        self.assertEqual(TeamPulseFeedback.objects.count(), 1)

        summary = self.client.get("/api/v1/pulse/summary")
        self.assertEqual(summary.status_code, 200)
        list_res = self.client.get("/api/v1/pulse")
        self.assertEqual(list_res.status_code, 200)
        self.assertEqual(len(list_res.json()), 1)
        data = summary.json()
        self.assertEqual(data["total_entries"], 1)
        self.assertEqual(data["average_friction"], 2.0)
        self.assertEqual(len(data["recent_entries"]), 1)
