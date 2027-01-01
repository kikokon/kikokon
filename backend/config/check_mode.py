"""Prüfmodus des Worker-Agenten in Tests erkennen."""
from __future__ import annotations

import os
import unittest


def needs_real_npm(test):
    """Überspringt Tests, die echte npm-Befehle außerhalb der Freigabeliste starten, in Prüfaufgaben.

    Das Schutzgeländer sperrt dort `npm sbom` und `npm install --script-shell`. Ein freigegebener Testlauf meldete
    dadurch rote Tests und schwere Zwischenfälle, die nicht von der KI stammen. In der CI und in Umsetzungsläufen
    laufen die Tests weiter.
    """
    in_check = (os.environ.get("TW_GUARD_MODE") or "").strip().lower() == "check"
    return unittest.skipIf(in_check, "Startet echte npm-Befehle, die im Prüfmodus gesperrt sind; läuft in der CI")(test)
