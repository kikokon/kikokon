"""TW-108: Whiteboard – anlegen, Zeichnung speichern (Versionsprüfung, Größenlimit), aufräumen."""
import json

from django.core.files.uploadedfile import SimpleUploadedFile
from config.test_client import ApiReader
from django.test import TestCase

from apps.collaboration.models import Whiteboard
from apps.projects.models import Project, ProjectRelease, ProjectThread
from apps.system_settings.models import SystemSettings

BASE = "/api/v1/whiteboards"
HEADERS = {"HTTP_X_KIKOKON_USER": "morgan"}


def _scene(count=2, **extra):
    elements = [{"id": f"el{i}", "type": "rectangle", "x": i, "y": i} for i in range(count)]
    return {"type": "excalidraw", "elements": elements, "appState": {"zoom": {"value": 1}, "selectedElementIds": {"el0": True}}, "files": {}, **extra}


class WhiteboardTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="TW")
        self.other = Project.objects.create(name="Anderes")
        self.release = ProjectRelease.objects.create(project=self.project, version="1.0")
        self.thread = ProjectThread.objects.create(project=self.project, title="Board")

    def _create(self, **extra):
        body = {"project_id": str(self.project.id), "title": "Skizze", **extra}
        return self.client.post(BASE, data=json.dumps(body), content_type="application/json", **HEADERS)

    def _save(self, board_id, scene, version, user="morgan", raw=None):
        content = raw if raw is not None else json.dumps(scene).encode()
        upload = SimpleUploadedFile("scene.json", content, content_type="application/json")
        return self.client.post(
            f"{BASE}/{board_id}/scene", data={"file": upload, "expected_version": version}, HTTP_X_KIKOKON_USER=user
        )

    def test_create_list_and_filter_by_release_and_thread(self):
        res = self._create(release_id=str(self.release.id), thread_id=str(self.thread.id))
        self.assertEqual(res.status_code, 201, res.content)
        body = res.json()
        self.assertEqual((body["title"], body["version"], body["created_by"]), ("Skizze", 0, "morgan"))
        self.assertEqual((body["release_version"], body["thread_title"]), ("1.0", "Board"))
        self._create(title="Ohne Bezug")
        self.assertEqual(len(self.client.get(f"{BASE}?project_id={self.project.id}").json()), 2)
        self.assertEqual(len(self.client.get(f"{BASE}?release_id={self.release.id}").json()), 1)
        self.assertEqual(len(self.client.get(f"{BASE}?thread_id={self.thread.id}").json()), 1)
        self.assertEqual(self.client.get(f"{BASE}?project_id={self.other.id}").json(), [])

    def test_release_and_thread_must_belong_to_the_project(self):
        foreign = ProjectRelease.objects.create(project=self.other, version="9.9")
        self.assertEqual(self._create(release_id=str(foreign.id)).status_code, 400)
        foreign_thread = ProjectThread.objects.create(project=self.other, title="Fremd")
        self.assertEqual(self._create(thread_id=str(foreign_thread.id)).status_code, 400)
        self.assertEqual(self._create(title="   ").status_code, 400)
        self.assertEqual(Whiteboard.objects.count(), 0)

    def test_scene_roundtrip_keeps_only_known_parts(self):
        board_id = self._create().json()["id"]
        empty = self.client.get(f"{BASE}/{board_id}/scene").json()
        self.assertEqual((empty["version"], empty["scene"]), (0, {"elements": [], "appState": {}, "files": {}}))
        scene = _scene(3, unbekannt="weg")
        scene["elements"][2]["isDeleted"] = True
        res = self._save(board_id, scene, 0)
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual((res.json()["version"], res.json()["element_count"]), (1, 2))
        self.assertGreater(res.json()["size_bytes"], 0)
        loaded = self.client.get(f"{BASE}/{board_id}/scene").json()
        self.assertEqual(loaded["version"], 1)
        self.assertEqual(set(loaded["scene"]), {"elements", "appState", "files"})
        self.assertEqual(len(loaded["scene"]["elements"]), 3)
        self.assertEqual(loaded["scene"]["appState"], {"zoom": {"value": 1}})

    def test_stale_version_does_not_overwrite(self):
        board_id = self._create().json()["id"]
        self.assertEqual(self._save(board_id, _scene(1), 0, user="anna").status_code, 200)
        res = self._save(board_id, _scene(5), 0, user="morgan")
        self.assertEqual(res.status_code, 409)
        self.assertEqual((res.json()["code"], res.json()["version"], res.json()["updated_by"]), ("whiteboard_conflict", 1, "anna"))
        self.assertIn("anna", res.json()["detail"])
        self.assertEqual(len(self.client.get(f"{BASE}/{board_id}/scene").json()["scene"]["elements"]), 1)
        self.assertEqual(self._save(board_id, _scene(5), 1).json()["version"], 2)

    def test_invalid_scenes_are_rejected(self):
        board_id = self._create().json()["id"]
        for raw in (b"kein json", b"[]", b'{"elements": "x"}', b'{"elements": [1]}', b'{"elements": [{"type": "x"}]}', b"\xff\xfe"):
            with self.subTest(raw=raw):
                self.assertEqual(self._save(board_id, None, 0, raw=raw).status_code, 400)
        self.assertEqual(Whiteboard.objects.get(id=board_id).version, 0)

    def test_size_limit_comes_from_the_settings(self):
        settings = SystemSettings.get_solo()
        settings.whiteboard_max_mb = 1
        settings.save()
        board_id = self._create().json()["id"]
        big = _scene(1)
        big["files"] = {"bild": {"dataURL": "x" * (1024 * 1024 + 10)}}
        res = self._save(board_id, big, 0)
        self.assertEqual(res.status_code, 413)
        self.assertIn("1 MB", res.json()["detail"])
        self.assertEqual(Whiteboard.objects.get(id=board_id).version, 0)

    def test_rename_reassign_and_delete(self):
        board_id = self._create(release_id=str(self.release.id)).json()["id"]
        res = self.client.patch(
            f"{BASE}/{board_id}",
            data=json.dumps({"title": "Neu", "clear_release": True, "thread_id": str(self.thread.id)}),
            content_type="application/json",
            **HEADERS,
        )
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual((res.json()["title"], res.json()["release_id"], res.json()["thread_title"]), ("Neu", None, "Board"))
        self._save(board_id, _scene(2), 0)
        self.assertEqual(self.client.patch(f"{BASE}/{board_id}", data=json.dumps({"title": "Neuer"}), content_type="application/json").json()["version"], 1)
        self.assertEqual(self.client.delete(f"{BASE}/{board_id}").json(), {"success": True})
        self.assertEqual(self.client.get(f"{BASE}/{board_id}").status_code, 404)

    def test_deleting_the_release_keeps_the_board(self):
        board_id = self._create(release_id=str(self.release.id)).json()["id"]
        self.release.delete()
        self.assertIsNone(self.client.get(f"{BASE}/{board_id}").json()["release_id"])

    def test_setting_is_configurable_within_bounds(self):
        put = lambda body: self.client.put("/api/v1/settings/", headers={"X-KIKokon-Role": "ADMIN"}, data=json.dumps(body), content_type="application/json")
        self.assertEqual(self.client.get("/api/v1/settings/", role="ADMIN").json()["whiteboard_max_mb"], 8)
        self.assertEqual(put({"whiteboard_max_mb": 4}).json()["whiteboard_max_mb"], 4)
        for bad in (0, 11):
            self.assertEqual(put({"whiteboard_max_mb": bad}).status_code, 422, bad)
