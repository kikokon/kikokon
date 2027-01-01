"""Der Überblick „So arbeitet ThreadWeaver“ steht in der App und in der Doku – beide müssen denselben Diagrammtext zeigen."""
from pathlib import Path
from unittest import SkipTest

from django.conf import settings
from django.test import SimpleTestCase

REPO = Path(settings.BASE_DIR).parent
SOURCE = REPO / "frontend" / "src" / "utils" / "kikokonFlow.ts"
DOC = REPO / "docs" / "einstieg" / "ablauf.md"


class ThreadWeaverFlowDocTests(SimpleTestCase):
    def test_doc_shows_the_same_diagram_as_the_app(self):
        if not SOURCE.exists() or not DOC.exists():
            raise SkipTest("Frontend-Quelltext oder Doku liegen hier nicht vor (z. B. im Backend-Image).")
        source = SOURCE.read_text(encoding="utf-8")
        start = source.index("KIKOKON_FLOW_CODE = `") + len("KIKOKON_FLOW_CODE = `")
        code = source[start:source.index("`;", start)]
        self.assertTrue(code.startswith("flowchart TB"))
        self.assertIn(f"```mermaid\n{code}\n```", DOC.read_text(encoding="utf-8"))
